using System.Globalization;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Validation;
using Microsoft.Extensions.Logging;

namespace CreatioAutoTests.Commands;

/// <summary>
/// Logs readable values at the end of a script without failing an otherwise passing run. Controls
/// on closed Freedom UI tabs are probed with the short absence budget; cancellation still propagates.
/// <c>end cancel-runs</c> first cancels every process run that started on the site since the case began and is still running
/// (a run 'start' or a menu item left waiting, S63-T01) - the call the Process Log's cancel makes - and names the runs in the report.
/// It first waits a grace (default 3 s, <c>end cancel-runs grace &lt;n&gt; second</c>) for the runs the case's last write starts (S63-T05).
/// </summary>
[Command("end", Validator = typeof(EndValidator), Usage = "end [cancel-runs [grace <n> second]]")]
public sealed class EndCommand : ICommand
{
    /// <summary>The <c>SysProcessStatus</c> of a run that has not finished (the platform's constant).</summary>
    internal const string RunningStatus = "ed2ae277-b6e2-df11-971b-001d60e938c6";

    private const int CancelWaitMs = 10000;
    private const int DefaultGraceMs = 3000;

    /// <summary>Cancels the case's runs when asked, then reports values for controls currently available on the open page.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        if (context.Command.ArgumentCount >= 1)
        {
            await Task.Delay(GraceMs(context.Command), cancellationToken).ConfigureAwait(false);
            await CancelRunsAsync(context, cancellationToken).ConfigureAwait(false);
        }

        var page = context.Session.CurrentPage;
        if (string.IsNullOrWhiteSpace(page))
        {
            context.Logger.LogInformation("End reached with no page open; no values to report.");
            return;
        }

        context.Logger.LogInformation("Values on {Page} at end of script:", page);

        foreach (var entry in context.Session.Catalog.Entries.Where(entry =>
                     string.Equals(entry.Page, page, StringComparison.OrdinalIgnoreCase)))
        {
            try
            {
                var element = context.Session.Materialize(new ResolvedTarget(entry.Code, entry));
                if (element is not IValueElement valueElement)
                {
                    continue;
                }

                // Freedom UI renders only the open tab, so most of a page's controls are legitimately
                // absent at any moment. Skip them quickly instead of waiting out the element timeout.
                if (element is IExistable existable &&
                    !await existable
                        .ExistsAsync(context.Session.Settings.AbsenceTimeoutMs, cancellationToken)
                        .ConfigureAwait(false))
                {
                    context.Logger.LogInformation("{Code}: not on the open tab", entry.Code);
                    continue;
                }

                var value = await valueElement.GetValueAsStringAsync(cancellationToken).ConfigureAwait(false);
                context.Logger.LogInformation("{Code}: {Value}", entry.Code, value);
            }
            catch (Exception ex) when (ex is not OperationCanceledException)
            {
                // 'end' is a diagnostic and must never turn a passing run into a failing one,
                // but a cancelled run still has to stop promptly.
                context.Logger.LogWarning(ex, "{Code}: unreadable.", entry.Code);
            }
        }
    }

    /// <summary>The grace of <c>end cancel-runs [grace &lt;n&gt; second]</c> in milliseconds: 3000 unless the line says another.</summary>
    internal static int GraceMs(ParsedCommand command) =>
        command.ArgumentCount == 4 ? int.Parse(command.ValueAt(2)!, CultureInfo.InvariantCulture) * 1000 : DefaultGraceMs;

    /// <summary>The OData filter of the runs still running that started at or after <paramref name="sinceUtc"/>.</summary>
    internal static string RunningSince(DateTime sinceUtc) =>
        "StartDate ge " + sinceUtc.ToUniversalTime().ToString("yyyy-MM-dd'T'HH:mm:ss.fff'Z'", CultureInfo.InvariantCulture) + " and Status/Id eq " + RunningStatus;

    // shortcut: every run of the site since the case began counts as the case's (one executor per site is the rule); a run id link to the case would need the platform to record one.
    private static async Task CancelRunsAsync(CommandContext context, CancellationToken cancellationToken)
    {
        var filter = RunningSince(context.Session.CaseStartedUtc);
        var runs = (await context.Session.QueryRecordsAsync("SysProcessLog", new[] { "Id" }, filter, 50, cancellationToken).ConfigureAwait(false))
            .Select(r => r["Id"]).ToArray();
        if (runs.Length == 0)
        {
            DevOnly.Note(context, "cancel-runs: no run of this case is still running");
            return;
        }

        await context.Session.CancelProcessRunsAsync(runs, cancellationToken).ConfigureAwait(false);
        var deadline = DateTime.UtcNow.AddMilliseconds(CancelWaitMs);
        IReadOnlyList<string> left;
        while ((left = await StillRunningAsync(context, runs, cancellationToken).ConfigureAwait(false)).Count > 0 && DateTime.UtcNow < deadline)
        {
            await Task.Delay(1000, cancellationToken).ConfigureAwait(false);
        }

        DevOnly.Note(context, "cancel-runs: cancelled " + string.Join(", ", runs.Except(left)));
        if (left.Count > 0)
        {
            throw new CommandFailedException("cancel-runs: still running after " + CancelWaitMs / 1000 + " s: " + string.Join(", ", left) + ".");
        }
    }

    private static async Task<IReadOnlyList<string>> StillRunningAsync(CommandContext context, IReadOnlyList<string> runs, CancellationToken cancellationToken) =>
        (await context.Session.QueryRecordsAsync("SysProcessLog", new[] { "Id" },
            "(" + string.Join(" or ", runs.Select(r => "Id eq " + r)) + ") and Status/Id eq " + RunningStatus, 50, cancellationToken).ConfigureAwait(false))
        .Select(r => r["Id"]).ToArray();
}

/// <summary>Shape of 'end': no argument, <c>cancel-runs</c>, or <c>cancel-runs grace &lt;0-60&gt; second</c>.</summary>
public sealed class EndValidator : ICommandValidator
{
    /// <summary>Accepts 'end', 'end cancel-runs' and 'end cancel-runs grace &lt;n&gt; second'.</summary>
    public ValidationResult Validate(ParsedCommand command, ValidationContext context) =>
        command.ArgumentCount == 0 || (command.ArgumentAt(0) is { IsQuoted: false, Value: "cancel-runs" } && (command.ArgumentCount == 1 ||
            (command.ArgumentCount == 4 && command.ArgumentAt(1) is { IsQuoted: false, Value: "grace" } && command.ArgumentAt(3) is { IsQuoted: false, Value: "second" } &&
             int.TryParse(command.ValueAt(2), out var seconds) && seconds is >= 0 and <= 60)))
            ? ValidationResult.Ok()
            : ValidationResult.Fail("'end' reads 'end', 'end cancel-runs' or 'end cancel-runs grace <0-60> second'.");
}
