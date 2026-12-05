using CreatioAutoTests.Frontend.Registry;

namespace CreatioAutoTests.Configuration;

/// <summary>Where each configuration file lives, relative to the working directory.</summary>
public sealed class ConfigurationPaths
{
    /// <summary>Relative path of the environment and user credentials file.</summary>
    public string Environment { get; set; } = "Configuration/creatio.env.config.json";

    /// <summary>Relative path of the site-wide service path file.</summary>
    public string Site { get; set; } = "Configuration/creatio.site.config.json";

    /// <summary>Directory holding one file per page, each with that page's elements.</summary>
    public string PagesDirectory { get; set; } = "Configuration/pages";

    /// <summary>True for the commands that need no page file: an empty or absent pages folder is then not an error.</summary>
    public bool AllowEmptyPages { get; set; }

    /// <summary>Relative path of object creation workflow definitions.</summary>
    public string Objects { get; set; } = "Configuration/objects.config.json";

    /// <summary>Directory holding one file per process a script may start. Optional.</summary>
    public string ProcessesDirectory { get; set; } = "Configuration/processes";

    /// <summary>Relative path of named scalar values used by scripts and object workflows.</summary>
    public string StaticValues { get; set; } = "Configuration/static.values.json";

    /// <summary>Relative path of optional execution timeout and reporting settings.</summary>
    public string RunSettings { get; set; } = "Configuration/run.config.json";

    /// <summary>Static values given for this run only (<c>--static name=value</c>); they win over static.values.json.</summary>
    public IDictionary<string, string> StaticOverrides { get; } = new Dictionary<string, string>(StringComparer.Ordinal);
}

/// <summary>
/// Everything read from disk for a run, validated as a whole. Building this is the first thing the
/// runner does, so a broken configuration is reported before a browser starts.
/// </summary>
public sealed class FrameworkConfiguration
{
    private readonly string _rootDirectory;
    private readonly ConfigurationPaths _paths;
    private readonly UiElementRegistry _registry;
    private readonly List<string> _warnings;

    private FrameworkConfiguration(
        EnvironmentConfig environment,
        SiteConfig site,
        RunSettings runSettings,
        ElementCatalog catalog,
        IReadOnlyDictionary<string, string> staticValues,
        IReadOnlyDictionary<string, ObjectDefinition> objects,
        IReadOnlyDictionary<string, ProcessDefinition> processes,
        string rootDirectory,
        ConfigurationPaths paths,
        UiElementRegistry registry,
        List<string> warnings)
    {
        _warnings = warnings;
        Environment = environment;
        Site = site;
        RunSettings = runSettings;
        Catalog = catalog;
        StaticValues = staticValues;
        Objects = objects;
        Processes = processes;
        _rootDirectory = rootDirectory;
        _paths = paths;
        _registry = registry;
    }

    /// <summary>
    /// Re-reads the pages directory. Called after the analysis phase so that test cases are
    /// validated against the configuration analysis has just written, not the one loaded at startup.
    /// </summary>
    public ElementCatalog RefreshCatalog()
    {
        Catalog = ElementCatalog.Build(LoadPages(new ConfigurationLoader(_rootDirectory), _paths, Environment, _rootDirectory), _registry);
        return Catalog;
    }

    /// <summary>Configuration/pages, then every <c>PagesFolders</c> entry (relative to the root; a missing one gives nothing).</summary>
    private static IReadOnlyList<PageDefinition> LoadPages(ConfigurationLoader loader, ConfigurationPaths paths, EnvironmentConfig environment, string root) =>
        loader.LoadPages(paths.PagesDirectory, allowEmpty: paths.AllowEmptyPages)
            .Concat(environment.PagesFolders.SelectMany(f => loader.LoadPages(Path.GetFullPath(f, root), optional: true)))
            .ToArray();

    /// <summary>The pages directory under the root: where analysis writes, wherever the process was started.</summary>
    public string PagesDirectoryPath => Path.GetFullPath(_paths.PagesDirectory, _rootDirectory);

    /// <summary>Target instance address and users loaded for this run.</summary>
    public EnvironmentConfig Environment { get; }

    /// <summary>Site-wide service path settings.</summary>
    public SiteConfig Site { get; }

    /// <summary>Optional runtime timeout, behavior, and report settings.</summary>
    public RunSettings RunSettings { get; }

    /// <summary>Current statically resolvable element catalog, refreshed after analysis when requested.</summary>
    public ElementCatalog Catalog { get; private set; }

    /// <summary>Named scalar values available to DSL commands and object creation.</summary>
    public IReadOnlyDictionary<string, string> StaticValues { get; }

    /// <summary>Object definitions keyed by name for the <c>create</c> command.</summary>
    public IReadOnlyDictionary<string, ObjectDefinition> Objects { get; }

    /// <summary>Process definitions keyed by schema name for the <c>start</c> command.</summary>
    public IReadOnlyDictionary<string, ProcessDefinition> Processes { get; }

    /// <summary>
    /// Adds the process files of one more folder (a package run's <c>integration/</c>, whatever the env config names); a file
    /// already loaded is skipped, a name declared in another file is the duplicate error naming both.
    /// </summary>
    public void LoadProcessesFrom(string folder)
    {
        var loader = new ConfigurationLoader(_rootDirectory);
        AddProcesses((Dictionary<string, ProcessDefinition>)Processes,
            loader.LoadProcesses(Path.GetFullPath(folder, _rootDirectory))
                .Where(p => Processes.GetValueOrDefault(p.Name)?.SourceFile != p.SourceFile));
        _warnings.AddRange(loader.Warnings.Except(_warnings));  // a second call over the same folder names a file once
    }

    /// <summary>The process files the loader skipped, one <c>skipped &lt;path&gt;: &lt;reason&gt;</c> line each.</summary>
    public IReadOnlyList<string> Warnings => _warnings;

    private static void AddProcesses(Dictionary<string, ProcessDefinition> processes, IEnumerable<ProcessDefinition> loaded)
    {
        foreach (var process in loaded)
        {
            if (!processes.TryAdd(process.Name, process))
            {
                throw new InvalidOperationException("Process '" + process.Name + "' is declared twice (" + process.SourceFile +
                                                    "); it is already defined in " + processes[process.Name].SourceFile + ".");
            }
        }
    }

    /// <summary>Folders scanned for process cases: ProcessCases when the key is absent, none when it is an empty list.</summary>
    public IReadOnlyList<string> ProcessCasesFolders => Rooted(Environment.ProcessCasesFolders ?? new List<string> { "ProcessCases" });

    /// <summary>Names a script may write after <c>use</c>: each user's alias, or its login when it has none.</summary>
    public IReadOnlyCollection<string> UserNames =>
        Environment.Users.Select(u => u.DisplayName).ToArray();

    /// <summary>Folders scanned for test cases: Cases when the key is absent, none when it is an empty list (S51-T01).</summary>
    public IReadOnlyList<string> CasesFolders => Rooted(Environment.CasesFolders ?? new List<string> { "Cases" });

    /// <summary>
    /// Folders scanned for analysis scripts. Empty when none are configured: analysis is opt-in,
    /// so a project that never describes pages automatically needs no such folder.
    /// </summary>
    public IReadOnlyList<string> AnalysisFolders => Rooted(Environment.AnalysisFolders);
    // A folder written relative is relative to --root, not to wherever the process was started (a CI job runs from elsewhere).
    private IReadOnlyList<string> Rooted(IEnumerable<string> folders) => folders.Select(f => Path.GetFullPath(f, _rootDirectory)).ToArray();

    /// <summary>Loads and validates all framework configuration rooted at the supplied working directory.</summary>
    public static FrameworkConfiguration Load(
        string rootDirectory,
        UiElementRegistry registry,
        ConfigurationPaths? paths = null)
    {
        paths ??= new ConfigurationPaths();
        rootDirectory = Path.GetFullPath(rootDirectory);
        var loader = new ConfigurationLoader(rootDirectory);

        var environment = loader.Load<EnvironmentConfig>(paths.Environment);
        if (string.IsNullOrWhiteSpace(environment.BaseUrl))
        {
            throw new InvalidOperationException("The environment configuration has no BaseUrl.");
        }

        if (environment.Users.Count == 0)
        {
            throw new InvalidOperationException("The environment configuration lists no users.");
        }

        var site = loader.Load<SiteConfig>(paths.Site);
        var runSettings = loader.LoadOrDefault<RunSettings>(paths.RunSettings);
        runSettings.ReportsDirectory = Path.GetFullPath(runSettings.ReportsDirectory, rootDirectory);
        runSettings.TestDataDirectory = Path.GetFullPath(runSettings.TestDataDirectory, rootDirectory);
        var staticValues = loader.LoadStaticValues(paths.StaticValues)
            .Concat(paths.StaticOverrides)
            .GroupBy(p => p.Key, StringComparer.Ordinal)
            .ToDictionary(g => g.Key, g => g.Last().Value, StringComparer.Ordinal);

        var catalog = ElementCatalog.Build(LoadPages(loader, paths, environment, rootDirectory), registry);

        var objects = loader
            .LoadOrDefault<ObjectsConfig>(paths.Objects)
            .Objects
            .ToDictionary(o => o.Name, o => o, StringComparer.OrdinalIgnoreCase);

        // Configuration/processes, then every process cases folder: a generated case keeps its process file beside it (S51)
        var processes = new Dictionary<string, ProcessDefinition>(StringComparer.OrdinalIgnoreCase);
        var processFolders = (environment.ProcessCasesFolders ?? new List<string> { "ProcessCases" }).Select(f => Path.GetFullPath(f, rootDirectory));
        AddProcesses(processes, new[] { paths.ProcessesDirectory }.Concat(processFolders).SelectMany(loader.LoadProcesses));

        return new FrameworkConfiguration(
            environment, site, runSettings, catalog, staticValues, objects, processes,
            rootDirectory, paths, registry, loader.Warnings.ToList());
    }
}
