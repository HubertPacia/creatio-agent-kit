namespace CreatioAutoTests.Execution;

/// <summary>
/// One argument of a DSL command. Whether it was quoted is recorded at tokenizing time so no
/// validator has to inspect the raw text again to tell a literal from an element reference.
/// </summary>
public sealed record CommandToken(string Value, bool IsQuoted)
{
    /// <summary>The token as written, quotes kept, when it had any: <c>UsrNumber="0008640"</c> (a quote may open mid-token).</summary>
    public string? Raw { get; init; }

    /// <summary>Formats the token while preserving its literal quotation when present.</summary>
    public override string ToString() => IsQuoted ? "\"" + Value + "\"" : Value;
}

/// <summary>A single non-empty, non-comment line of an .act file after tokenizing.</summary>
public sealed record ParsedCommand(
    int LineNumber,
    string RawText,
    string Keyword,
    IReadOnlyList<CommandToken> Arguments)
{
    /// <summary>Trailing performance budget in milliseconds, or -1 for an invalid budget.</summary>
    public int? BudgetMilliseconds { get; init; }

    /// <summary>Observations of <c>within &lt;ms&gt; over &lt;n&gt;</c>; null for the single-observation form.</summary>
    public int? Observations { get; init; }

    /// <summary>Warm-up runs before the observations (<c>warm &lt;k&gt;</c>), not measured.</summary>
    public int Warmups { get; init; }

    /// <summary>The percentile (1-100) of the observations compared with the budget; 95 unless <c>p&lt;q&gt;</c> is given.</summary>
    public int Percentile { get; init; } = 95;

    /// <summary>Number of command arguments after its keyword.</summary>
    public int ArgumentCount => Arguments.Count;

    /// <summary>Returns an argument token by position, or null when the position is absent.</summary>
    public CommandToken? ArgumentAt(int index) =>
        index >= 0 && index < Arguments.Count ? Arguments[index] : null;

    /// <summary>Returns an argument value by position, discarding its quotation metadata.</summary>
    public string? ValueAt(int index) => ArgumentAt(index)?.Value;

    /// <summary>Formats the original DSL source line with its line number.</summary>
    public override string ToString() => "line " + LineNumber + ": " + RawText;
}
