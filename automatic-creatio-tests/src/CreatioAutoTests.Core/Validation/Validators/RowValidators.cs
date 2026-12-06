using System.Text.Json;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;

namespace CreatioAutoTests.Validation.Validators;

/// <summary>
/// Shape of 'check-row':
///   check-row X Column=Value;Column=Value exists
///   check-row X Column=Value not exists
/// The cell list is parsed here, and the columns it names are checked against the element's
/// <c>columns</c> when the page file declares them.
/// </summary>
public sealed class RowCheckValidator : ICommandValidator
{
    /// <summary>Validates the target, the cell list and the trailing expectation.</summary>
    public ValidationResult Validate(ParsedCommand command, ValidationContext context)
    {
        if (command.ArgumentCount >= 4 && DataShapes.Is(command, command.ArgumentCount - 3, "within"))
        {
            if (!WaitShapes.TrySplit(command, command.Keyword, out var line, out _, out var budgetError))
            {
                return ValidationResult.Fail(budgetError);
            }

            command = line;
        }

        if (command.ArgumentCount < 3)
        {
            return ValidationResult.Fail(
                "'check-row' takes a code, cells and an expectation: 'check-row <code> Column=Value;Column=Value [not] exists'.");
        }

        var code = command.ValueAt(0)!;
        if (!context.TryResolve(code, out var target, out var resolveError))
        {
            return ValidationResult.Fail("'check-row' cannot run: " + resolveError + ".");
        }

        if (!target.Entry.Supports(typeof(IRowed)))
        {
            return ValidationResult.Fail("'" + code + "' is a " + target.Entry.Definition.Type + " and has no rows.");
        }

        var rest = command.Arguments.Skip(1).ToArray();
        if (RowPositions.IsCount(rest))
        {
            if (!RowPositions.TryParseCount(rest, out _, out _, out var countError))
            {
                return ValidationResult.Fail("'check-row' cannot count rows: " + countError + ".");
            }

            return target.Entry.Supports(typeof(IRowPositioned))
                ? ValidationResult.Ok(target)
                : ValidationResult.Fail("'" + code + "' is a " + target.Entry.Definition.Type + " and cannot count its rows.");
        }

        if (RowValidation.StyleForm(command, out var styleCells, out _, out _))
        {
            return !target.Entry.Supports(typeof(IRowStyled))
                ? ValidationResult.Fail("'" + code + "' is a " + target.Entry.Definition.Type + " and cannot tell the style of its rows.")
                : RowValidation.CheckCells(code, target, styleCells) ?? ValidationResult.Ok(target);
        }

        var expectation = RecordCheckValidator.Expectation(command, out var cellTokens);
        if (expectation is null)
        {
            return ValidationResult.Fail("'check-row' must end in 'exists' or 'not exists', or in 'has style \"<property>: <value>\"'.");
        }

        return RowValidation.CheckCells(code, target, cellTokens) ?? ValidationResult.Ok(target);
    }
}

/// <summary>Shape of 'select-row' and 'delete-row': a code followed by the cells that name the row.</summary>
public sealed class RowTargetValidator : ICommandValidator
{
    /// <summary>Validates the target and the cell list.</summary>
    public ValidationResult Validate(ParsedCommand command, ValidationContext context)
    {
        if (command.ArgumentCount < 2)
        {
            return ValidationResult.Fail(
                "'" + command.Keyword + "' takes a code and the cells that name the row: '" + command.Keyword + " <code> Column=Value;Column=Value'.");
        }

        var code = command.ValueAt(0)!;
        if (!context.TryResolve(code, out var target, out var resolveError))
        {
            return ValidationResult.Fail("'" + command.Keyword + "' cannot run: " + resolveError + ".");
        }

        if (!target.Entry.Supports(typeof(IRowed)))
        {
            return ValidationResult.Fail("'" + code + "' is a " + target.Entry.Definition.Type + " and has no rows.");
        }

        var rest = command.Arguments.Skip(1).ToArray();
        if (command.Keyword is "select-row" or "open-row" && RowPositions.IsPositional(rest))
        {
            if (!RowPositions.TryParsePosition(rest, out _, out var positionError))
            {
                return ValidationResult.Fail("'" + command.Keyword + "' cannot read the row: " + positionError + ".");
            }

            return target.Entry.Supports(typeof(IRowPositioned))
                ? ValidationResult.Ok(target)
                : ValidationResult.Fail("'" + code + "' is a " + target.Entry.Definition.Type + " and has no rows by position.");
        }

        return RowValidation.CheckCells(code, target, rest) ?? ValidationResult.Ok(target);
    }
}

/// <summary>Shape of 'on': one configured page, which later lines then resolve against.</summary>
public sealed class OnPageValidator : ICommandValidator
{
    /// <summary>Validates the page name and advances the virtual page.</summary>
    public ValidationResult Validate(ParsedCommand command, ValidationContext context)
    {
        var inDialog = command.ArgumentCount == 3 && IsWord(command, 1, "in") && IsWord(command, 2, "dialog");
        if ((command.ArgumentCount != 1 && !inDialog) || string.IsNullOrWhiteSpace(command.ValueAt(0)))
        {
            return ValidationResult.Fail("'on' takes one page name: 'on <page>', or 'on <page> in dialog' for a page shown in a modal over the open one.");
        }

        var page = command.ValueAt(0)!;
        if (!context.Catalog.PageExists(page))
        {
            return ValidationResult.Fail(
                "Page '" + page + "' is not configured. Known pages: " + string.Join(", ", context.Catalog.PageNames) + ".");
        }

        return ValidationResult.OkOnPage(page);
    }

    private static bool IsWord(ParsedCommand command, int index, string word) =>
        command.ArgumentAt(index) is { IsQuoted: false } token && string.Equals(token.Value, word, StringComparison.OrdinalIgnoreCase);
}

internal static class RowValidation
{
    /// <summary>The <c>&lt;cells&gt; has style "&lt;property&gt;: &lt;value&gt;"</c> end of a 'check-row' line; false for any other form.</summary>
    public static bool StyleForm(ParsedCommand command, out IReadOnlyList<CommandToken> cells, out string property, out string value)
    {
        cells = Array.Empty<CommandToken>();
        property = value = string.Empty;
        var n = command.ArgumentCount;
        if (n < 5 || !DataShapes.Is(command, n - 3, "has") || !DataShapes.Is(command, n - 2, "style") || command.Arguments[n - 1] is not { IsQuoted: true } css)
        {
            return false;
        }

        var colon = css.Value.IndexOf(':');
        if (colon < 1)
        {
            return false;
        }

        cells = command.Arguments.Skip(1).Take(n - 4).ToArray();
        property = css.Value[..colon].Trim();
        value = css.Value[(colon + 1)..].Trim();
        return property.Length > 0 && value.Length > 0;
    }

    /// <summary>Parses the cell list and checks its columns against the declared ones; null when all is well.</summary>
    public static ValidationResult? CheckCells(string code, ResolvedTarget target, IReadOnlyList<CommandToken> tokens)
    {
        if (tokens.Count == 0)
        {
            return ValidationResult.Fail("'" + code + "' needs the cells that name the row: 'Column=Value;Column=Value'.");
        }

        var text = RecordAssignments.Rejoin(tokens);
        if (!RecordAssignments.TryParse(text, out var cells, out var parseError))
        {
            return ValidationResult.Fail("The cells of '" + code + "' cannot be read: " + parseError + ".");
        }

        var extra = target.Entry.Definition.Extra;
        if (extra is null || !extra.TryGetValue("columns", out var declared) || declared.ValueKind != JsonValueKind.Array || declared.GetArrayLength() == 0)
        {
            return null;
        }

        var columns = declared.EnumerateArray().Select(c => c.GetString() ?? string.Empty).Where(c => c.Length > 0).ToArray();
        var unknown = cells.Select(c => c.Column).FirstOrDefault(c => !columns.Contains(c, StringComparer.OrdinalIgnoreCase));

        return unknown is null
            ? null
            : ValidationResult.Fail("'" + code + "' has no column '" + unknown + "'. Its columns are: " + string.Join(", ", columns.Select(c => "'" + c + "'")) + ".");
    }
}
