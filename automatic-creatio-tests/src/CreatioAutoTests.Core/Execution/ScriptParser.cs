using System.Globalization;
using System.Text;

namespace CreatioAutoTests.Execution;

/// <summary>
/// Turns an .act file into tokens. Only lexical concerns live here; whether a command makes sense
/// is decided by the validation layer.
/// </summary>
public sealed class ScriptParser
{
    /// <summary>First character of a whole-line DSL comment.</summary>
    public const char CommentPrefix = '#';

    /// <summary>Parses every meaningful line of a script, preserving original line numbers.</summary>
    public IReadOnlyList<ParsedCommand> Parse(IEnumerable<string> lines)
    {
        ArgumentNullException.ThrowIfNull(lines);

        var result = new List<ParsedCommand>();
        var lineNumber = 0;

        foreach (var line in lines)
        {
            lineNumber++;
            var trimmed = line.Trim();

            if (trimmed.Length == 0 || trimmed[0] == CommentPrefix)
            {
                continue;
            }

            var tokens = Tokenize(trimmed);
            if (tokens.Count == 0)
            {
                continue;
            }

            var keyword = tokens[0].Value;
            var arguments = tokens.Skip(1).ToArray();

            var command = new ParsedCommand(lineNumber, trimmed, keyword, arguments);
            var at = Array.FindLastIndex(arguments, a => !a.IsQuoted && a.Value.Equals("within", StringComparison.OrdinalIgnoreCase));
            if (at >= 0 && at + 2 < arguments.Length && !arguments[at + 2].IsQuoted &&
                arguments[at + 2].Value.Equals("over", StringComparison.OrdinalIgnoreCase))
            {
                command = ParseOver(command, arguments, at);
            }
            else if (arguments is [.., { IsQuoted: false } marker, { IsQuoted: false } duration] &&
                marker.Value.Equals("within", StringComparison.OrdinalIgnoreCase) &&
                duration.Value.EndsWith("ms", StringComparison.OrdinalIgnoreCase))
            {
                var valid = int.TryParse(duration.Value.AsSpan(0, duration.Value.Length - 2),
                    NumberStyles.None, CultureInfo.InvariantCulture, out var milliseconds);
                command = command with
                {
                    Arguments = arguments[..^2],
                    BudgetMilliseconds = valid ? milliseconds : -1
                };
            }

            result.Add(command);
        }

        return result;
    }

    /// <summary><c>within &lt;ms&gt;[ms] over &lt;n&gt; [warm &lt;k&gt;] [p&lt;q&gt;]</c>; a malformed tail gives a budget of -1 (the validator says why).</summary>
    private static ParsedCommand ParseOver(ParsedCommand command, CommandToken[] arguments, int at)
    {
        var tail = arguments[(at + 1)..].Select(a => a.IsQuoted ? "\"" : a.Value).ToArray();
        int Number(string text) => int.TryParse(text, NumberStyles.None, CultureInfo.InvariantCulture, out var v) ? v : -1;
        var budget = Number(tail[0].EndsWith("ms", StringComparison.OrdinalIgnoreCase) ? tail[0][..^2] : tail[0]);
        var n = tail.Length > 2 ? Number(tail[2]) : -1;
        var warm = 0;
        var q = 95;
        var i = 3;
        if (i + 1 < tail.Length && tail[i].Equals("warm", StringComparison.OrdinalIgnoreCase))
        {
            warm = Number(tail[i + 1]);
            i += 2;
        }

        if (i < tail.Length && tail[i].Length > 1 && char.ToLowerInvariant(tail[i][0]) == 'p')
        {
            q = Number(tail[i][1..]);
            i++;
        }

        var valid = budget >= 0 && n >= 1 && warm >= 0 && q is >= 1 and <= 100 && i == tail.Length;
        return command with
        {
            Arguments = arguments[..at],
            BudgetMilliseconds = valid ? budget : -1,
            Observations = n,
            Warmups = warm,
            Percentile = q
        };
    }

    /// <summary>
    /// The header directives: the <c># key</c> and <c># key: value</c> comment lines before the first command,
    /// for example <c># writes</c> and <c># ac: AC-02</c>. Keys are lower case; a bare key has an empty value.
    /// A comment of several words without a colon is just a comment.
    /// </summary>
    public static IReadOnlyDictionary<string, string> Directives(IEnumerable<string> lines)
    {
        ArgumentNullException.ThrowIfNull(lines);
        var result = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);

        foreach (var line in lines)
        {
            var trimmed = line.Trim();
            if (trimmed.Length == 0)
            {
                continue;
            }

            if (trimmed[0] != CommentPrefix)
            {
                break;
            }

            var match = DirectivePattern.Match(trimmed);
            if (match.Success)
            {
                result[match.Groups[1].Value.ToLowerInvariant()] = match.Groups[2].Value.Trim();
            }
        }

        return result;
    }

    private static readonly System.Text.RegularExpressions.Regex DirectivePattern =
        new(@"^#\s*([A-Za-z][\w-]*)\s*(?::\s*(.*))?$", System.Text.RegularExpressions.RegexOptions.CultureInvariant);

    /// <summary>Reads and tokenizes every meaningful line in a script file.</summary>
    public IReadOnlyList<ParsedCommand> ParseFile(string path) => Parse(File.ReadAllLines(path));

    /// <summary>
    /// Splits on whitespace outside double quotes. A quoted run becomes one token and remembers
    /// that it was quoted, which is how 'set X "Y"' is told apart from 'set X Y'.
    /// </summary>
    public static IReadOnlyList<CommandToken> Tokenize(string text)
    {
        var tokens = new List<CommandToken>();
        var buffer = new StringBuilder();
        var raw = new StringBuilder();
        var inQuotes = false;
        var quotedToken = false;

        void Flush()
        {
            if (buffer.Length > 0 || quotedToken)
            {
                tokens.Add(new CommandToken(buffer.ToString(), quotedToken) { Raw = quotedToken ? raw.ToString() : null });
                buffer.Clear();
            }

            raw.Clear();
            quotedToken = false;
        }

        foreach (var c in text)
        {
            if (char.IsWhiteSpace(c) && !inQuotes)
            {
                Flush();
                continue;
            }

            raw.Append(c);
            if (c == '"')
            {
                inQuotes = !inQuotes;
                quotedToken = true;
                continue;
            }

            buffer.Append(c);
        }

        Flush();
        return tokens;
    }
}
