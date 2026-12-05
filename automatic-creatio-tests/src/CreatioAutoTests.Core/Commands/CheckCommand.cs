using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Validation.Validators;

namespace CreatioAutoTests.Commands;

/// <summary>
/// Asserts presence or state.
///   check X exists          - X is in the DOM and its caption matches the configured label
///   check X not exists      - X is absent
///   check X is [not] required
///   check X is [not] readonly
///   check X is [not] editable
///   check X is [not] shown  - waits up to the element timeout for a rule to show or hide X
///   check G rows are "a" "b" [column C] | row N is "a" [column C] | row N has [not] class c | active row is N - the rows of a grid
///   check A is before B     - A comes before B in the page (panels, buttons)
///   check X columns         - the grid renders exactly the configured columns, in that order
///   check console no errors [except "regex"] - no browser console error (or uncaught page error) so far
///   check network no errors [except "regex"] - no failed request and no 4xx / 5xx answer so far (the regex is matched against "METHOD url")
/// Presence deliberately does not assert required or readonly: those are separate, explicit lines.
/// </summary>
[Command("check",
    Validator = typeof(StateCheckValidator),
    SupportedTargets = new[] { typeof(IExistable) },
    Usage = "check <code> [not] exists | check <code> is [not] required|readonly|editable|shown | check <code> columns | check <grid> rows are \"a\" \"b\" [column <caption>] | row <N> is \"a\" | row <N> has [not] class <name> | active row is <N> | check <a> is before <b> | check console|network no errors [except \"<regex>\"]")]
public sealed class CheckCommand : ICommand
{
    /// <summary>Asserts validated presence, absence, required, or readonly state on the target.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        if (DialogShapes.IsDialog(context.Command))
        {
            await CheckDialogAsync(context, cancellationToken).ConfigureAwait(false);
            return;
        }

        if (StateCheckValidator.ConsoleForm(context.Command, out var except) == true)
        {
            var allowed = except is null ? null : new System.Text.RegularExpressions.Regex(except);
            if (string.Equals(context.Command.ValueAt(0), "network", StringComparison.OrdinalIgnoreCase))
            {
                var bad = context.Session.Network
                    .Where(n => n.IsError && (allowed is null || !allowed.IsMatch(n.Method + " " + n.Url))).ToArray();
                if (bad.Length > 0)
                {
                    throw new CommandFailedException(bad.Length + " network error(s): " + string.Join(" | ", bad.Take(5).Select(n => n.ToString().Trim())));
                }

                return;
            }

            var errors = context.Session.ConsoleErrors.Where(e => allowed is null || !allowed.IsMatch(e)).ToArray();
            if (errors.Length > 0)
            {
                throw new CommandFailedException(errors.Length + " console error(s): " + string.Join(" | ", errors.Take(5).Select(e => e.Length > 200 ? e[..200] : e)));
            }

            return;
        }

        if (GridRowForms.IsForm(context.Command))
        {
            await CheckGridRowsAsync(context, cancellationToken).ConfigureAwait(false);
            return;
        }

        if (context.Targets.Count == 2)
        {
            await CheckOrderAsync(context, cancellationToken).ConfigureAwait(false);
            return;
        }

        var element = context.Target<IExistable>();
        var arguments = context.Command.Arguments.Skip(1).Select(a => a.Value.ToLowerInvariant()).ToArray();

        switch (arguments)
        {
            case ["exists"]:
                await AssertExistsAsync(element, cancellationToken).ConfigureAwait(false);
                return;

            case ["not", "exists"]:
                // Absence is the expected answer here, so it gets the short budget - unless the line before changed a value: the page
                // rule that hides the control runs a moment later, so absence is awaited for the element budget (a pass returns at once).
                var settings = context.Session.Settings;
                if (element is IVisibilityAware visibility && IsAfterChange(context.Session))
                {
                    if (!await visibility.IsShownAsync(false, settings.ElementTimeoutMs, cancellationToken).ConfigureAwait(false))
                    {
                        throw new CommandFailedException("'" + element.Code + "' is on the page but was expected to be absent.");
                    }

                    return;
                }

                if (await element
                        .ExistsAsync(context.Session.Settings.AbsenceTimeoutMs, cancellationToken)
                        .ConfigureAwait(false))
                {
                    throw new CommandFailedException("'" + element.Code + "' is on the page but was expected to be absent.");
                }

                return;

            case ["columns"]:
                await AssertColumnsAsync(context, cancellationToken).ConfigureAwait(false);
                return;

            case ["is", var property]:
                await AssertStateAsync(context, element, property, expected: true, cancellationToken).ConfigureAwait(false);
                return;

            case ["is", "not", var property]:
                await AssertStateAsync(context, element, property, expected: false, cancellationToken).ConfigureAwait(false);
                return;

            default:
                throw new CommandFailedException("Unsupported form of 'check': " + context.Command.RawText + ".");
        }
    }

    /// <summary>'check A is before B': both elements are on the page and A comes first in the document.</summary>
    private static async Task CheckOrderAsync(CommandContext context, CancellationToken cancellationToken)
    {
        var (first, second) = (context.Target<IPositioned>(0), context.Target<IPositioned>(1));
        foreach (var e in new[] { first, second }.Cast<IExistable>())
        {
            if (!await e.ExistsAsync(cancellationToken).ConfigureAwait(false))
            {
                throw new CommandFailedException("'" + e.Code + "' was not found on the page.");
            }
        }

        if (!await first.IsBeforeAsync(second, cancellationToken).ConfigureAwait(false))
        {
            throw new CommandFailedException("'" + first.Code + "' is not before '" + second.Code + "' on the page.");
        }
    }

    /// <summary>The grid forms: the rows are read again until the assertion holds or the element budget ends (a list fills a moment after the page).</summary>
    private static async Task CheckGridRowsAsync(CommandContext context, CancellationToken cancellationToken)
    {
        GridRowForms.TryParse(context.Command, context.ResolveValue, out var check, out _);
        var grid = context.Target<IGridRowsReadable>();
        var deadline = DateTime.UtcNow.AddMilliseconds(context.Session.Settings.ElementTimeoutMs);
        while (true)
        {
            var failure = GridRowChecks.Evaluate(grid.Code, check, await grid.ReadGridRowsAsync(check.Column, cancellationToken).ConfigureAwait(false));
            if (failure is null)
            {
                return;
            }

            if (DateTime.UtcNow >= deadline)
            {
                throw new CommandFailedException(failure);
            }

            await Task.Delay(300, cancellationToken).ConfigureAwait(false);
        }
    }

    /// <summary>
    /// 'check dialog ...': waits up to the element timeout for the condition (a dialog is a thing that appears), then fails with
    /// what the page showed at the end: the number of dialogs and their text.
    /// </summary>
    private static async Task CheckDialogAsync(CommandContext context, CancellationToken cancellationToken)
    {
        DialogShapes.TryParseCheck(context.Command, out var check, out _);
        var argument = check.Kind is "contains" or "matches" ? check with { Argument = context.ResolveValue(2) } : check;
        var seen = await DialogProbe.WaitAsync(context.Session.RequirePage(), argument.Holds, context.Session.Settings.ElementTimeoutMs,
            argument.SettleMs, cancellationToken).ConfigureAwait(false);
        if (!argument.Holds(seen))
        {
            throw new CommandFailedException("expected " + argument.Describe() + "; the page shows " +
                (seen.Count == 0 ? "no dialog" : seen.Count + " dialog(s): " + string.Join(" | ", seen.Select(d => "\"" + OneLine(d.Text) + "\" [" + string.Join(", ", d.Buttons) + "]"))) + ".");
        }
    }

    private static string OneLine(string text)
    {
        var line = string.Join(" / ", text.Split('\n', StringSplitOptions.RemoveEmptyEntries | StringSplitOptions.TrimEntries));
        return line.Length > 300 ? line[..300] + "..." : line;
    }

    /// <summary>
    /// Presence also confirms the caption, so that a renamed field fails with a message naming both
    /// captions instead of a bare "not found".
    /// </summary>
    /// <summary>True while a changing line finished no longer ago than the element budget.</summary>
    internal static bool IsAfterChange(IExecutionSession session) =>
        (DateTime.UtcNow - session.LastChangeUtc).TotalMilliseconds < session.Settings.ElementTimeoutMs;

    private static async Task AssertExistsAsync(IExistable element, CancellationToken cancellationToken)
    {
        if (!await element.ExistsAsync(cancellationToken).ConfigureAwait(false))
        {
            throw new CommandFailedException("'" + element.Code + "' was not found on the page.");
        }

        if (element is not ILabeled labeled || string.IsNullOrWhiteSpace(element.Label))
        {
            return;
        }

        var actual = await labeled.GetActualLabelAsync(cancellationToken).ConfigureAwait(false);
        var expected = UiElementBase.NormalizeLabel(element.Label);

        if (actual is null)
        {
            throw new CommandFailedException(
                "'" + element.Code + "' renders no caption, but the configuration expects '" + expected + "'.");
        }

        if (!string.Equals(actual, expected, StringComparison.Ordinal))
        {
            throw new CommandFailedException(
                "'" + element.Code + "' is labelled '" + actual + "' but the configuration expects '" + expected + "'.");
        }
    }

    /// <summary>
    /// Compares rendered columns with the configured ones, order included.
    ///
    /// The message names the first position that differs rather than only reporting a mismatch:
    /// two columns swapped and a column renamed look identical in a bare pass/fail, and they are
    /// entirely different page changes.
    /// </summary>
    private static async Task AssertColumnsAsync(CommandContext context, CancellationToken cancellationToken)
    {
        var grid = context.Target<IColumned>();
        var expected = grid.ExpectedColumns;
        var actual = await grid.GetColumnsAsync(cancellationToken).ConfigureAwait(false);

        for (var i = 0; i < Math.Min(expected.Count, actual.Count); i++)
        {
            if (!string.Equals(
                    UiElementBase.NormalizeLabel(actual[i]),
                    UiElementBase.NormalizeLabel(expected[i]),
                    StringComparison.Ordinal))
            {
                throw new CommandFailedException(
                    "'" + grid.Code + "' has '" + actual[i] + "' in column " + (i + 1) +
                    " but the configuration expects '" + expected[i] + "'. Columns are [" +
                    Describe(actual) + "], expected [" + Describe(expected) + "].");
            }
        }

        if (expected.Count != actual.Count)
        {
            throw new CommandFailedException(
                "'" + grid.Code + "' renders " + actual.Count + " column(s) but the configuration expects " +
                expected.Count + ". Columns are [" + Describe(actual) + "], expected [" + Describe(expected) + "].");
        }
    }

    private static string Describe(IReadOnlyList<string> columns) =>
        columns.Count == 0 ? string.Empty : string.Join(", ", columns.Select(c => "'" + c + "'"));

    private static async Task AssertStateAsync(
        CommandContext context,
        IExistable element,
        string property,
        bool expected,
        CancellationToken cancellationToken)
    {
        if (property == "shown")
        {
            // The wait is the assertion: a rule's effect is polled up to the element timeout, never sampled.
            if (!await context.Target<IVisibilityAware>()
                    .IsShownAsync(expected, context.Session.Settings.ElementTimeoutMs, cancellationToken).ConfigureAwait(false))
            {
                throw new CommandFailedException(
                    "'" + element.Code + "' was expected to be " + (expected ? string.Empty : "not ") + "shown, but " +
                    (expected ? "it is absent or hidden" : "it is still on the page") + " after " +
                    context.Session.Settings.ElementTimeoutMs + " ms.");
            }

            return;
        }

        Func<Task<bool>> read = property switch
        {
            "required" => () => context.Target<IStateAware>().IsRequiredAsync(cancellationToken),
            "readonly" => () => context.Target<IStateAware>().IsReadOnlyAsync(cancellationToken),
            "editable" => () => context.Target<IEditableAware>().IsEditableAsync(cancellationToken),
            _ => throw new CommandFailedException("Unknown property '" + property + "'."),
        };

        // Like 'shown', the state is polled: a page rule applies it a moment after the line before.
        var actual = await PollStateAsync(read, expected, context.Session.Settings.ElementTimeoutMs, cancellationToken).ConfigureAwait(false);

        if (actual != expected)
        {
            throw new CommandFailedException(
                "'" + element.Code + "' is " + (actual ? string.Empty : "not ") + property +
                " but was expected to be " + (expected ? string.Empty : "not ") + property + ".");
        }
    }

    /// <summary>Reads a state until it equals the expected one or the budget ends; returns the last value read.</summary>
    internal static async Task<bool> PollStateAsync(Func<Task<bool>> read, bool expected, int timeoutMs, CancellationToken cancellationToken)
    {
        var deadline = DateTime.UtcNow.AddMilliseconds(timeoutMs);
        while (true)
        {
            var actual = await read().ConfigureAwait(false);
            if (actual == expected || DateTime.UtcNow >= deadline)
            {
                return actual;
            }

            await Task.Delay(200, cancellationToken).ConfigureAwait(false);
        }
    }
}
