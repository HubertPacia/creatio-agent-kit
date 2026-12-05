namespace CreatioAutoTests.Execution;

/// <summary>
/// The forms that name a row by its place instead of its cells: <c>first</c>, <c>row &lt;n&gt;</c> (from 1),
/// and, for 'check-row', <c>count &lt;op&gt; &lt;n&gt;</c>. Lexical, so validation and the command read them the same way.
/// A cell list always holds an <c>=</c>, which is how the two are told apart.
/// </summary>
public static class RowPositions
{
    private static readonly string[] CountOperators = { "eq", "ne", "gt", "ge", "lt", "le" };

    /// <summary>Whether the tokens after the code name a row by position: they start with <c>first</c> or <c>row</c> and hold no <c>=</c>.</summary>
    public static bool IsPositional(IReadOnlyList<CommandToken> tokens) =>
        tokens.Count > 0 && !tokens[0].IsQuoted && !tokens.Any(t => t.Value.Contains('=')) &&
        (Is(tokens[0], "first") || Is(tokens[0], "row"));

    /// <summary>Whether the tokens after the code are a row count comparison: they start with <c>count</c> and hold no <c>=</c>.</summary>
    public static bool IsCount(IReadOnlyList<CommandToken> tokens) =>
        tokens.Count > 0 && !tokens[0].IsQuoted && !tokens.Any(t => t.Value.Contains('=')) && Is(tokens[0], "count");

    /// <summary>Reads <c>first</c> or <c>row &lt;n&gt;</c> into a 1-based position.</summary>
    public static bool TryParsePosition(IReadOnlyList<CommandToken> tokens, out int position, out string error)
    {
        position = 0;
        if (tokens.Count == 1 && Is(tokens[0], "first"))
        {
            position = 1;
            error = string.Empty;
            return true;
        }

        if (tokens.Count == 2 && Is(tokens[0], "row"))
        {
            if (!int.TryParse(tokens[1].Value, out var number))
            {
                error = "'" + tokens[1].Value + "' is not a row number: 'row <n>' takes a whole number from 1";
                return false;
            }

            if (number < 1)
            {
                error = "rows are numbered from 1; 'row " + number + "' names no row";
                return false;
            }

            position = number;
            error = string.Empty;
            return true;
        }

        error = "a row by position is 'first' or 'row <n>'";
        return false;
    }

    /// <summary>Reads <c>count &lt;op&gt; &lt;n&gt;</c>.</summary>
    public static bool TryParseCount(IReadOnlyList<CommandToken> tokens, out string op, out int expected, out string error)
    {
        op = string.Empty;
        expected = 0;
        if (tokens.Count != 3 || !Is(tokens[0], "count"))
        {
            error = "a row count check is 'count <" + string.Join("|", CountOperators) + "> <n>'";
            return false;
        }

        op = tokens[1].Value.ToLowerInvariant();
        if (!CountOperators.Contains(op))
        {
            error = "operator '" + tokens[1].Value + "' does not apply to a row count. Allowed: " + string.Join(", ", CountOperators);
            return false;
        }

        if (!int.TryParse(tokens[2].Value, out expected) || expected < 0)
        {
            error = "'" + tokens[2].Value + "' is not a row count: it takes a whole number from 0";
            return false;
        }

        error = string.Empty;
        return true;
    }

    private static bool Is(CommandToken token, string word) =>
        string.Equals(token.Value, word, StringComparison.OrdinalIgnoreCase);
}
