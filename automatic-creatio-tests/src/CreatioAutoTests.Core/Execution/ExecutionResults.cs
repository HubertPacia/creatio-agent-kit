namespace CreatioAutoTests.Execution;

/// <summary>How one command finished.</summary>
public sealed record CommandOutcome(
    ExecutionStep Step,
    bool Success,
    string? Message,
    TimeSpan Duration)
{
    /// <summary>Source line of the command whose execution produced this outcome.</summary>
    public int LineNumber => Step.Command.LineNumber;

    /// <summary>Original DSL text of the command for reports and diagnostics.</summary>
    public string RawText => Step.Command.RawText;

    /// <summary>Measured command duration selected for display, when timing is enabled.</summary>
    public TimeSpan? ReportedDuration { get; init; }

    /// <summary>Formatted timing for report rows that display it.</summary>
    internal string? Timing => ReportedDuration is { } elapsed
        ? FormattableString.Invariant($"took {elapsed.TotalMilliseconds:0.###} ms")
        : null;

    /// <summary>Formats the command result as a report-ready success or failure line.</summary>
    public override string ToString() =>
        (Success ? "ok   " : "FAIL ") + "line " + LineNumber + ": " + RawText +
        (Timing is { } timing ? " (" + timing + ")" : string.Empty) +
        (Message is null ? string.Empty : " -- " + Message);
}

/// <summary>Everything that happened to one .act file.</summary>
public sealed class TestCaseResult
{
    /// <summary>Logical test case name derived from the script file.</summary>
    public required string Name { get; init; }

    /// <summary>Path of the script that produced this result.</summary>
    public required string FilePath { get; init; }

    /// <summary>Elapsed execution time, excluding static validation.</summary>
    public TimeSpan Duration { get; set; }

    /// <summary>Problems found before anything ran. When non-empty nothing was executed.</summary>
    public IReadOnlyList<ValidationIssue> ValidationIssues { get; init; } = Array.Empty<ValidationIssue>();

    /// <summary>One outcome for each execution attempt after successful validation.</summary>
    public List<CommandOutcome> Outcomes { get; } = new();

    /// <summary>The acceptance criterion the case proves (<c># ac:</c>), or null.</summary>
    public string? AcceptanceCriterion { get; init; }

    /// <summary>The task folder of the case (<c># task:</c>), or null.</summary>
    public string? Task { get; init; }

    /// <summary>The framework gap of a case that was listed, not run (<c># framework:</c>), or null.</summary>
    public string? FrameworkGap { get; init; }

    /// <summary>Browser console errors of the case, when the run settings ask to capture them.</summary>
    public IReadOnlyList<string> ConsoleErrors { get; set; } = Array.Empty<string>();

    /// <summary>The whole browser console of the case (every message, page error, failed or 4xx / 5xx request), always collected; the text report writes it to a file.</summary>
    public IReadOnlyList<string> ConsoleLog { get; set; } = Array.Empty<string>();

    /// <summary>Every request of the case with its duration; the text report writes it to a file.</summary>
    public IReadOnlyList<NetworkEntry> Network { get; set; } = Array.Empty<NetworkEntry>();

    /// <summary>One line per dev-only action (<c>seed</c>, <c>fire-timer</c>) the case took; the text report prints them.</summary>
    public IReadOnlyList<string> DevNotes { get; set; } = Array.Empty<string>();

    /// <summary>Screenshot of the page at the first failed command, or null.</summary>
    public string? Screenshot { get; set; }

    /// <summary>The case's network log file, set by the text report writer.</summary>
    public string? NetworkFile { get; set; }

    /// <summary>Set when the run itself broke, as opposed to a test assertion failing.</summary>
    public string? RunError { get; set; }

    /// <summary>Whether the script had no pre-execution validation issues.</summary>
    public bool IsValid => ValidationIssues.Count == 0;

    /// <summary>True only when validation passed, no run error occurred, and every attempted command succeeded.</summary>
    public bool Success => IsValid && RunError is null && Outcomes.All(o => o.Success);

    /// <summary>Command outcomes that failed assertions or browser operations during the run.</summary>
    public IEnumerable<CommandOutcome> Failures => Outcomes.Where(o => !o.Success);

    /// <summary>Short reason a case did not pass, suitable for a one-line report row.</summary>
    public string? FailureSummary
    {
        get
        {
            if (!IsValid)
            {
                return ValidationIssues.Count + " validation error(s)";
            }

            if (RunError is not null)
            {
                return RunError;
            }

            var first = Failures.FirstOrDefault();
            return first is null ? null : "line " + first.LineNumber + ": " + first.Message;
        }
    }
}
