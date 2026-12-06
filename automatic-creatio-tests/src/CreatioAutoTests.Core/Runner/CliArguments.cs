namespace CreatioAutoTests.Runner;

/// <summary>
/// The command line of the CLI: the command is the first word that is not an option or an option's
/// value, so the global options may come before it (<c>--root &lt;dir&gt; schemas Contact</c>).
/// </summary>
public sealed class CliArguments
{
    /// <summary>The commands that are not a test run.</summary>
    public static readonly IReadOnlyList<string> Commands = new[] { "analyse", "schemas" };

    // options that take the next word as their value; anything else starting with '-' is a flag
    private static readonly HashSet<string> ValueOptions = new(StringComparer.Ordinal)
    {
        "--root", "--filter", "--static", "--package", "--project", "--task-folder", "--task",
        "--name", "--user", "--path", "--entity", "--env",
    };

    private static readonly string[] GlobalOptions =
    {
        "--root", "--static", "--no-color", "--verbose", "--trace", "--timings", "--help", "-h", "--env", "--project",
    };

    private static readonly string[] SchemasOptions = { "--entity", "--filter", "--classic", "--list-pages" };

    private readonly string[] _args;

    private CliArguments(string[] args, IReadOnlyList<string> words)
    {
        _args = args;
        Words = words;
    }

    /// <summary>The command line as given.</summary>
    public string[] Args => _args;

    /// <summary>The words that are neither options nor option values, in order.</summary>
    public IReadOnlyList<string> Words { get; }

    /// <summary>The first word: a command, or an unknown one (see <see cref="UnknownCommand"/>); null when there is none.</summary>
    public string? Command => Words.Count > 0 ? Words[0] : null;

    /// <summary>The command when it is one of <see cref="Commands"/>; otherwise null.</summary>
    public string? KnownCommand =>
        Commands.FirstOrDefault(c => string.Equals(c, Command, StringComparison.OrdinalIgnoreCase));

    /// <summary>A first word that is no command: the run is refused instead of running 0 cases.</summary>
    public bool UnknownCommand => Command is not null && KnownCommand is null;

    /// <summary>The word after the command, which is the search text of <c>schemas</c> and the address of <c>analyse</c>.</summary>
    public string? Argument => Words.Count > 1 ? Words[1] : null;

    /// <summary>Splits a command line.</summary>
    public static CliArguments Parse(string[] args)
    {
        var words = new List<string>();
        for (var i = 0; i < args.Length; i++)
        {
            if (args[i].StartsWith('-'))
            {
                if (ValueOptions.Contains(args[i]))
                {
                    i++;
                }

                continue;
            }

            words.Add(args[i]);
        }

        return new CliArguments(args, words);
    }

    /// <summary>Whether the flag is on the command line.</summary>
    public bool Has(string name) => _args.Contains(name);

    /// <summary>The value after an option, or null.</summary>
    public string? Option(string name)
    {
        var index = Array.IndexOf(_args, name);
        return index >= 0 && index + 1 < _args.Length ? _args[index + 1] : null;
    }

    /// <summary>
    /// Why <c>schemas</c> cannot run: an option it does not know, or a second search text. Null when the line is fine.
    /// An unknown option is an error because it used to be ignored, and the default list came back as if it had been understood.
    /// </summary>
    public string? SchemasError()
    {
        var unknown = _args.FirstOrDefault(a => a.StartsWith('-') && !SchemasOptions.Contains(a) && !GlobalOptions.Contains(a));
        if (unknown is not null)
        {
            return "schemas has no option " + unknown + ".";
        }

        return Words.Count > 2 ? "schemas takes one search text, found '" + Words[1] + "' and '" + Words[2] + "'." : null;
    }
}
