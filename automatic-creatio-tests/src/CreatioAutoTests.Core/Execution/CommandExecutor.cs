using System.Diagnostics;
using CreatioAutoTests.Validation;
using CreatioAutoTests.Commands;
using CreatioAutoTests.Frontend;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;

namespace CreatioAutoTests.Execution;

/// <summary>
/// The second of the two passes. Runs an already validated plan: nothing is parsed, resolved or
/// type checked here, so this layer only deals with what the browser actually does.
/// </summary>
public sealed class CommandExecutor
{
    private readonly IServiceProvider _services;
    private readonly ILoggerFactory _loggerFactory;
    private readonly ILogger<CommandExecutor> _logger;

    /// <summary>Initializes command activation and logger creation for executing validated plan steps.</summary>
    public CommandExecutor(IServiceProvider services, ILoggerFactory loggerFactory)
    {
        _services = services ?? throw new ArgumentNullException(nameof(services));
        _loggerFactory = loggerFactory ?? throw new ArgumentNullException(nameof(loggerFactory));
        _logger = loggerFactory.CreateLogger<CommandExecutor>();
    }

    /// <summary>
    /// Executes every step of the plan. Stops at the first failure unless the run settings ask for
    /// the whole case to be attempted.
    /// </summary>
    public async Task<TestCaseResult> ExecuteAsync(
        ExecutionPlan plan,
        IExecutionSession session,
        CancellationToken cancellationToken = default)
    {
        ArgumentNullException.ThrowIfNull(plan);
        ArgumentNullException.ThrowIfNull(session);

        var result = new TestCaseResult
        {
            Name = plan.TestName,
            FilePath = plan.FilePath,
            ValidationIssues = plan.Issues,
            AcceptanceCriterion = plan.AcceptanceCriterion,
            Task = plan.Task,
        };

        if (!plan.IsValid)
        {
            return result;
        }

        var stopwatch = Stopwatch.StartNew();

        try
        {
            var failedAt = -1;
            for (var i = 0; i < plan.Steps.Count; i++)
            {
                var step = plan.Steps[i];
                var outcome = await ExecuteStepAsync(step, session, cancellationToken).ConfigureAwait(false);
                result.Outcomes.Add(outcome);

                if (outcome.Success)
                {
                    continue;
                }

                result.Screenshot ??= await TakeScreenshotAsync(session, plan.TestName).ConfigureAwait(false);

                // A case that writes stops at its first failure: a later Save must not land after a step that did not happen.
                if (!session.Settings.ContinueOnFailure || plan.StopOnFailure)
                {
                    failedAt = i;
                    break;
                }
            }

            if (failedAt >= 0)
            {
                await RunRemainingDeletesAsync(plan, failedAt, session, cancellationToken).ConfigureAwait(false);
            }
        }
        finally
        {
            // The records the case inserted go whatever happened; a record that stays is a broken run, not a pass.
            var left = await session.CleanupAsync(CancellationToken.None).ConfigureAwait(false);
            if (left.Count > 0)
            {
                result.RunError = "cleanup left " + left.Count + " record(s): " + string.Join("; ", left);
                _logger.LogError("{Name}: {Error}", plan.TestName, result.RunError);
            }

            if (session.Settings.CaptureConsole)
            {
                result.ConsoleErrors = session.ConsoleErrors.ToArray();
            }

            result.DevNotes = session.DevNotes.ToArray();
            result.ConsoleLog = session.ConsoleLog.ToArray();
            result.Network = session.Network.ToArray();
        }

        stopwatch.Stop();
        result.Duration = stopwatch.Elapsed;

        return result;
    }

    /// <summary>
    /// A case stopped at a failure still runs its later <c>delete-record</c> lines (S11-T19): they remove what a page or a process created and
    /// no alias knows, so the cleanup of inserted records does not reach them. A line that finds no record is silent (the failure came before the
    /// record existed); the others are reported under the failure as <c>cleanup:</c>. <c>delete $alias</c> lines are the session cleanup's.
    /// </summary>
    private async Task RunRemainingDeletesAsync(ExecutionPlan plan, int failedAt, IExecutionSession session, CancellationToken cancellationToken)
    {
        foreach (var step in plan.Steps.Skip(failedAt + 1).Where(s => s.Registration.Keyword == "delete-record"))
        {
            var outcome = await ExecuteStepAsync(step, session, cancellationToken).ConfigureAwait(false);
            if (outcome.Success)
            {
                session.DevNotes.Add("cleanup: " + step.Command.RawText);
            }
            else if (outcome.Message is { } why && !why.Contains("no record to delete", StringComparison.Ordinal))
            {
                session.DevNotes.Add("cleanup: delete failed " + why + " (" + step.Command.RawText + ")");
            }
        }
    }

    // The page as it was when the command failed, before a later command or the cleanup changes it.
    private async Task<string?> TakeScreenshotAsync(IExecutionSession session, string caseName)
    {
        var safe = string.Concat(caseName.Select(c => Path.GetInvalidFileNameChars().Contains(c) ? '_' : c));
        var path = Path.GetFullPath(Path.Combine(session.Settings.ReportsDirectory, "screenshots", safe + ".png"));
        try
        {
            return await session.ScreenshotAsync(path).ConfigureAwait(false) ? path : null;
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            _logger.LogWarning("{Name}: no screenshot: {Message}", caseName, ex.Message);
            return null;
        }
    }

    /// <summary>Lines after which a page rule may still be hiding or showing controls: 'check X not exists' waits for it (S11-T13).</summary>
    private static readonly HashSet<string> ChangingKeywords = new(new[] { "set", "clear", "click", "answer", "upload" }, StringComparer.OrdinalIgnoreCase);

    private async Task<CommandOutcome> ExecuteStepAsync(
        ExecutionStep step,
        IExecutionSession session,
        CancellationToken cancellationToken)
    {
        var stopwatch = Stopwatch.StartNew();
        var budget = step.Command.BudgetMilliseconds;
        var showTiming = budget.HasValue || session.Settings.Timings;
        long? callStarted = null;
        TimeSpan? callDuration = null;

        CommandOutcome Outcome(bool success, string? message) =>
            new(step, success, message, stopwatch.Elapsed)
            {
                ReportedDuration = showTiming
                    ? callDuration ?? (callStarted is long started ? Stopwatch.GetElapsedTime(started) : stopwatch.Elapsed)
                    : null
            };

        try
        {
            // A run of 'check-process' lines all look back from the same moment: the line before the action they are about.
            if (!string.Equals(step.Registration.Keyword, "check-process", StringComparison.OrdinalIgnoreCase))
            {
                session.MarkLineStart();
            }

            var tabBefore = session.ActiveTabCode;
            await EnsureTabsAsync(step, session, cancellationToken).ConfigureAwait(false);
            if (session.ActiveTabCode != tabBefore)
            {
                _logger.LogDebug("line {Line}: opened tab {Tab} for the elements of the line.", step.Command.LineNumber, session.ActiveTabCode);
            }

            var elements = MaterializeTargets(step, session);
            var logger = _loggerFactory.CreateLogger(step.Registration.ImplementationType);
            var context = new CommandContext(step, elements, session, logger);

            var command = (ICommand)ActivatorUtilities.GetServiceOrCreateInstance(
                _services,
                step.Registration.ImplementationType);

            _logger.LogDebug("line {Line}: {Text}", step.Command.LineNumber, step.Command.RawText);

            if (showTiming)
            {
                callStarted = Stopwatch.GetTimestamp();
            }

            var verdict = string.Empty;
            if (step.Command.Observations is int observations)
            {
                (callDuration, verdict) = await ObserveAsync(step, context, command, observations, cancellationToken).ConfigureAwait(false);
            }
            else
            {
                await command.ExecuteAsync(context, cancellationToken).ConfigureAwait(false);
                if (callStarted is long started)
                {
                    callDuration = Stopwatch.GetElapsedTime(started);
                }

                verdict = budget.HasValue ? "single observation" : string.Empty;
            }

            TrackTab(step, session);
            if (ChangingKeywords.Contains(step.Registration.Keyword))
            {
                session.MarkChange();
            }

            if (budget is int milliseconds && callDuration > TimeSpan.FromMilliseconds(milliseconds))
            {
                throw new CommandFailedException("Exceeded the performance budget of " + milliseconds + " ms" +
                                                 (verdict.Length > 0 ? " (" + verdict + ")" : string.Empty) + ".");
            }

            stopwatch.Stop();
            return Outcome(true, verdict.Length > 0 ? verdict : null);
        }
        catch (OperationCanceledException ex) when (ex.InnerException is TimeoutException && !cancellationToken.IsCancellationRequested)
        {
            stopwatch.Stop();
            var message = $"timeout after {session.Settings.HttpTimeoutSeconds} s";
            _logger.LogWarning("line {Line} failed: {Message}", step.Command.LineNumber, message);
            return Outcome(false, message);
        }
        catch (CommandFailedException ex)
        {
            stopwatch.Stop();
            var outcome = Outcome(false, ex.Message);
            _logger.LogWarning("line {Line} failed: {Message}", step.Command.LineNumber, ex.Message);
            return outcome;
        }
        catch (Exception ex) when (ex is not OperationCanceledException)
        {
            stopwatch.Stop();
            var outcome = Outcome(false, ex.GetType().Name + ": " + ex.Message);
            _logger.LogError(ex, "line {Line} threw.", step.Command.LineNumber);
            return outcome;
        }
    }

    /// <summary>
    /// Runs the command <c>warm</c> + <c>over</c> times (the warm-ups are not measured) and returns the chosen percentile and a one-line
    /// distribution for the report; any failed run fails the line. The command is repeated as is: its side effects repeat with it.
    /// </summary>
    private static async Task<(TimeSpan Percentile, string Summary)> ObserveAsync(
        ExecutionStep step, CommandContext context, ICommand command, int observations, CancellationToken cancellationToken)
    {
        var command0 = step.Command;
        var times = new List<double>();
        var errors = 0;
        string? firstError = null;
        for (var run = 0; run < command0.Warmups + observations; run++)
        {
            var started = Stopwatch.GetTimestamp();
            try
            {
                await command.ExecuteAsync(context, cancellationToken).ConfigureAwait(false);
            }
            catch (CommandFailedException ex)
            {
                errors++;
                firstError ??= ex.Message;
                continue;
            }

            if (run >= command0.Warmups)
            {
                times.Add(Stopwatch.GetElapsedTime(started).TotalMilliseconds);
            }
        }

        times.Sort();
        var rank = times.Count == 0 ? 0 : Math.Max(1, (int)Math.Ceiling(command0.Percentile / 100.0 * times.Count));
        var chosen = times.Count == 0 ? 0 : times[rank - 1];
        var summary = FormattableString.Invariant(
            $"over {observations} warm {command0.Warmups} concurrency 1 p{command0.Percentile}: min {(times.Count == 0 ? 0 : times[0]):0.#} median {(times.Count == 0 ? 0 : times[times.Count / 2]):0.#} p{command0.Percentile} {chosen:0.#} max {(times.Count == 0 ? 0 : times[^1]):0.#} ms, errors {errors}, budget {command0.BudgetMilliseconds} ms");
        if (errors > 0)
        {
            throw new CommandFailedException(errors + " run(s) failed (" + summary + "); first: " + firstError);
        }

        return (TimeSpan.FromMilliseconds(chosen), summary);
    }

    // How long a toggle panel gets to show the element before its tab is clicked once more.
    private const int TogglePanelWaitMs = 3000;

    private static bool IsTabControl(ResolvedTarget target) =>
        target.Definition.Type is "Tab" or "TabPanel" or "ToggleTab";

    /// <summary>
    /// A command on an element that lies on another tab of the page opens that tab first, so a case no longer starts with 'click GeneralInfoTab'
    /// (S11-T06). Validation inserts nothing; the page's tab is unknown after 'open', so the first command clicks its tab once.
    /// </summary>
    internal static async Task EnsureTabsAsync(ExecutionStep step, IExecutionSession session, CancellationToken cancellationToken)
    {
        foreach (var target in step.Targets)
        {
            var code = target.Definition.Tab;
            if (string.IsNullOrWhiteSpace(code) || IsTabControl(target) || string.Equals(code, session.ActiveTabCode, StringComparison.Ordinal))
            {
                continue;
            }

            if (code.IndexOf('/') is var slash and > 0 && session.Catalog.TryGetElement(target.Page, code[..slash], out var group) && group.Definition.Type == "ToggleTab")
            {
                // '<group>/<caption>': a toggle group's tab, as 'analyse' writes it for a control on its panel (S48-T11).
                if (session.Materialize(new ResolvedTarget(group.Definition.Code, group)) is IValueElement toggle)
                {
                    // The panel may need a second click to open (S45-T08); the element itself tells whether it did.
                    for (var click = 0; click < 2; click++)
                    {
                        await toggle.SetValueFromStringAsync(code[(slash + 1)..], cancellationToken).ConfigureAwait(false);
                        if (session.Materialize(target) is not IVisibilityAware shown || await shown.IsShownAsync(true, TogglePanelWaitMs, cancellationToken).ConfigureAwait(false))
                        {
                            break;
                        }
                    }

                    session.ActiveTabCode = code;
                }

                continue;
            }

            if (!session.Catalog.TryGetElement(target.Page, code, out var entry))
            {
                continue;
            }

            if (entry.Definition.Type == "ToggleTab")
            {
                await OpenTogglePanelAsync(target, entry, session, cancellationToken).ConfigureAwait(false);
                continue;
            }

            if (entry.Definition.Type != "Tab")
            {
                continue;
            }

            if (session.Materialize(new ResolvedTarget(code, entry)) is IClickable tab)
            {
                await tab.ClickAsync(cancellationToken).ConfigureAwait(false);
                session.ActiveTabCode = code;
            }
        }
    }

    /// <summary>
    /// The element's <c>tab</c> names a toggle group (S45-T08): the group is set to the caption whose <c>panels</c> entry is the element.
    /// A group that lists no panel for the element cannot be told which caption to open, so the line fails instead of running on a closed panel.
    /// </summary>
    private static async Task OpenTogglePanelAsync(ResolvedTarget target, CreatioAutoTests.Configuration.CatalogEntry entry, IExecutionSession session, CancellationToken cancellationToken)
    {
        var panels = entry.Definition.BindOptions<Frontend.Controls.ToggleTabOptions>().Panels;
        var caption = panels.FirstOrDefault(p => p.Value == target.Code).Key
            ?? throw new CommandFailedException("'" + target.Code + "' lies on toggle group '" + entry.Definition.Code + "', which lists no caption for it in 'panels'.");
        var open = entry.Definition.Code + "/" + caption;
        if (session.ActiveTabCode != open && session.Materialize(new ResolvedTarget(entry.Definition.Code, entry)) is IValueElement toggle)
        {
            await toggle.SetValueFromStringAsync(caption, cancellationToken).ConfigureAwait(false);
            session.ActiveTabCode = open;
        }
    }

    /// <summary>What the line left open: a clicked tab is known, a tab panel set by caption is not.</summary>
    private static void TrackTab(ExecutionStep step, IExecutionSession session)
    {
        if (step.Targets.Count == 0)
        {
            return;
        }

        var keyword = step.Registration.Keyword;
        if (keyword.Equals("click", StringComparison.OrdinalIgnoreCase) && step.Targets[0].Definition.Type == "Tab")
        {
            session.ActiveTabCode = step.Targets[0].Code;
        }
        else if (keyword.Equals("set", StringComparison.OrdinalIgnoreCase) && step.Targets[0].Definition.Type is "TabPanel" or "ToggleTab")
        {
            session.ActiveTabCode = null;
        }
    }

    /// <summary>Turns the targets the validator resolved into live elements on the open page.</summary>
    private static IReadOnlyList<IUiElement> MaterializeTargets(ExecutionStep step, IExecutionSession session)
    {
        if (step.Targets.Count == 0)
        {
            return Array.Empty<IUiElement>();
        }

        var elements = new IUiElement[step.Targets.Count];
        for (var i = 0; i < step.Targets.Count; i++)
        {
            elements[i] = session.Materialize(step.Targets[i]);
        }

        return elements;
    }
}
