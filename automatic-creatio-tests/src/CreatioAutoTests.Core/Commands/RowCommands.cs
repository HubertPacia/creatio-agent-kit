using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Validation.Validators;

namespace CreatioAutoTests.Commands;

/// <summary>
/// Asserts that a row with the given cell values is, or is not, among the rows an element renders.
///   check-row Products Product=Pump;Quantity=2 exists
///   check-row Products Product=Pump not exists
///   check-row Products count gt 0
///   check-row Files Name=a.pdf;State="Rejected" has style "text-decoration: line-through"
///   check-row Files Name=a.pdf exists within 10 second
/// Any form may end in <c>within &lt;n&gt; second|minute</c>: the grid is read again until the line holds or the budget ends (S63-T05).
/// Cells are named by the column captions; a list that is only counted takes a row count comparison.
/// </summary>
[Command("check-row",
    Validator = typeof(RowCheckValidator),
    SupportedTargets = new[] { typeof(IRowed) },
    Usage = "check-row <code> Column=Value;Column=Value [not] exists | has style \"<property>: <value>\" | count eq|ne|gt|ge|lt|le <n>, each [within <n> second|minute]")]
public sealed class CheckRowCommand : ICommand
{
    /// <summary>Compares the presence of the described row, or the row count, with the expectation the line ends in.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        if (WaitShapes.TrySplit(context.Command, "check-row", out var line, out var budgetMs, out _))
        {
            var inner = new CommandContext(context.Step with { Command = line }, context.Targets, context.Session, context.Logger);
            await WaitPolling.PollAsync(() => CheckOnceAsync(inner, cancellationToken), budgetMs, context, cancellationToken).ConfigureAwait(false);
            return;
        }

        await CheckOnceAsync(context, cancellationToken).ConfigureAwait(false);
    }

    private static async Task CheckOnceAsync(CommandContext context, CancellationToken cancellationToken)
    {
        var rest = context.Command.Arguments.Skip(1).ToArray();
        if (RowValidation.StyleForm(context.Command, out var styleCells, out var property, out var wanted))
        {
            var styled = context.Target<IRowStyled>();
            var cells = RowCommands.Cells(context, styleCells);
            var actual = await styled.RowStyleAsync(cells, property, cancellationToken).ConfigureAwait(false)
                         ?? throw new CommandFailedException("'" + styled.Code + "' has no row " + string.Join("; ", cells) + ".");
            if (!actual.Contains(wanted, StringComparison.OrdinalIgnoreCase))
            {
                throw new CommandFailedException("'" + styled.Code + "' row " + string.Join("; ", cells) + " has " + property + " \"" + actual + "\", which does not contain \"" + wanted + "\".");
            }

            return;
        }

        if (RowPositions.IsCount(rest))
        {
            if (!RowPositions.TryParseCount(rest, out var op, out var count, out var countError))
            {
                throw new CommandFailedException("'" + context.Command.RawText + "' passed validation but cannot be read: " + countError + ".");
            }

            var counted = context.Target<IRowPositioned>();
            var rows = await counted.CountRowsAsync(cancellationToken).ConfigureAwait(false);
            if (!ValueComparer.Satisfies(ValueKind.Number, rows.ToString(System.Globalization.CultureInfo.InvariantCulture),
                    count.ToString(System.Globalization.CultureInfo.InvariantCulture), op))
            {
                throw new CommandFailedException("'" + counted.Code + "' has " + rows + " row(s), which is not " + op + " " + count + ".");
            }

            return;
        }

        var expected = RecordCheckValidator.Expectation(context.Command, out var tokens)
                       ?? throw new CommandFailedException("'" + context.Command.RawText + "' must end in 'exists' or 'not exists'.");

        var rowCells = RowCommands.Cells(context, tokens);
        var element = context.Target<IRowed>();
        var found = await element.HasRowAsync(rowCells, cancellationToken).ConfigureAwait(false);

        if (found != expected)
        {
            throw new CommandFailedException(
                "'" + element.Code + "' " + (found ? "has" : "has no") + " row " + string.Join("; ", rowCells) +
                " but it was expected " + (expected ? "to be there." : "not to be."));
        }
    }
}

/// <summary>Selects the row with the given cell values or place: <c>select-row Products Product=Pump</c>, <c>select-row Products first</c>, <c>select-row Products row 3</c>.</summary>
[Command("select-row",
    Validator = typeof(RowTargetValidator),
    SupportedTargets = new[] { typeof(IRowed) },
    Usage = "select-row <code> Column=Value;Column=Value | first | row <n>")]
public sealed class SelectRowCommand : ICommand
{
    /// <summary>Clicks the described row.</summary>
    public Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var rest = context.Command.Arguments.Skip(1).ToArray();
        return RowPositions.IsPositional(rest)
            ? context.Target<IRowPositioned>().SelectRowAtAsync(RowCommands.Position(context, rest), cancellationToken)
            : context.Target<IRowed>().SelectRowAsync(RowCommands.Cells(context, rest), cancellationToken);
    }
}

/// <summary>Opens the record of the row with the given cell values or place: <c>open-row Orders Name=14004</c>, <c>open-row Orders first</c>, then <c>on OrderClassic</c>.</summary>
[Command("open-row",
    Validator = typeof(RowTargetValidator),
    SupportedTargets = new[] { typeof(IRowed) },
    Usage = "open-row <code> Column=Value;Column=Value | first | row <n>")]
public sealed class OpenRowCommand : ICommand
{
    /// <summary>Opens the described row's record.</summary>
    public Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var rest = context.Command.Arguments.Skip(1).ToArray();
        return RowPositions.IsPositional(rest)
            ? context.Target<IRowPositioned>().OpenRowAtAsync(RowCommands.Position(context, rest), cancellationToken)
            : context.Target<IRowed>().OpenRowAsync(RowCommands.Cells(context, rest), cancellationToken);
    }
}

/// <summary>
/// Deletes the row with the given cell values through the element's own delete action, answering
/// the confirmation. The record is gone from the database when the line completes.
/// </summary>
[Command("delete-row",
    Validator = typeof(RowTargetValidator),
    SupportedTargets = new[] { typeof(IRowed) },
    Usage = "delete-row <code> Column=Value;Column=Value")]
public sealed class DeleteRowCommand : ICommand
{
    /// <summary>Deletes the described row.</summary>
    public Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default) =>
        context.Target<IRowed>().DeleteRowAsync(RowCommands.Cells(context, context.Command.Arguments.Skip(1)), cancellationToken);
}

/// <summary>
/// Declares which configured page the browser is on after Creatio navigated by itself: a button
/// that opened another record, a link that was followed. Nothing is navigated; the open page is
/// rebound so that later lines resolve their codes against the right configuration.
///   click ServicesAddButton
///   on ServiceClassic
/// </summary>
[Command("on", Validator = typeof(OnPageValidator), Usage = "on <page> [in dialog]")]
public sealed class OnCommand : ICommand
{
    /// <summary>Rebinds the open page to the named configuration and waits for it to be ready; 'in dialog' scopes it to the modal over the page.</summary>
    public Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default) =>
        context.Command.ArgumentCount == 3
            ? context.Session.AdoptPageInDialogAsync(context.Command.ValueAt(0)!, cancellationToken)
            : context.Session.AdoptPageAsync(context.Command.ValueAt(0)!, cancellationToken);
}

internal static class RowCommands
{
    /// <summary>Reads the 1-based position that validation already accepted.</summary>
    public static int Position(CommandContext context, IReadOnlyList<CommandToken> tokens)
    {
        if (!RowPositions.TryParsePosition(tokens, out var position, out var error))
        {
            throw new CommandFailedException("'" + context.Command.RawText + "' passed validation but cannot be read: " + error + ".");
        }

        return position;
    }

    /// <summary>Reads the cell list that validation already accepted.</summary>
    public static IReadOnlyList<RecordAssignment> Cells(CommandContext context, IEnumerable<CommandToken> tokens)
    {
        var text = RecordAssignments.Rejoin(tokens);
        if (!RecordAssignments.TryParse(text, out var cells, out var error))
        {
            throw new CommandFailedException("'" + context.Command.RawText + "' passed validation but cannot be read: " + error + ".");
        }

        return cells;
    }
}
