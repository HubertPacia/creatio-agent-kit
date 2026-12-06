using CreatioAutoTests.Configuration;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Runner;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging;
using Microsoft.Extensions.Logging.Console;

namespace CreatioAutoTests.Cli;

/// <summary>
/// Standalone entry point. The framework itself has no test-runner dependency, so this is a thin
/// shell over <see cref="TestRunner"/>; an NUnit fixture is an alternative shell over the same API.
/// </summary>
public static class Program
{
    /// <summary>Runs CLI analysis, validation, or test execution and returns its process exit code.</summary>
    public static async Task<int> Main(string[] args)
    {
        Console.OutputEncoding = System.Text.Encoding.UTF8;
        if (args.Contains("--help") || args.Contains("-h"))
        {
            PrintUsage();
            return 0;
        }

        var cli = CliArguments.Parse(args);
        if (cli.UnknownCommand)
        {
            Console.Error.WriteLine("Unknown command '" + cli.Command + "'. The command is the first word; the options may come before it.");
            PrintUsage();
            return 2;
        }

        // 'analyse <path>' describes a page and writes its configuration; everything else runs tests.
        var analysing = cli.KnownCommand == "analyse";

        // 'schemas' answers the question you have before you can analyse anything: what are this
        // instance's pages called. The names are rarely what you would guess.
        var listingSchemas = cli.KnownCommand == "schemas";
        if (listingSchemas && cli.SchemasError() is { } schemasError)
        {
            Console.Error.WriteLine(schemasError);
            Console.Error.WriteLine(SchemasUsage);
            return 2;
        }

        var root = GetOption(args, "--root") ?? Directory.GetCurrentDirectory();
        var filter = GetOption(args, "--filter");
        var validateOnly = args.Contains("--validate-only");
        var analyseFirst = args.Contains("--analyse") || args.Contains("--analyze");
        var analyseOnly = args.Contains("--analyse-only") || args.Contains("--analyze-only");
        var verbose = args.Contains("--verbose");

        try
        {
            var services = new ServiceCollection();

            services.AddLogging(builder => builder
                .AddSimpleConsole(options =>
                {
                    options.SingleLine = true;
                    if (args.Contains("--no-color"))
                    {
                        options.ColorBehavior = LoggerColorBehavior.Disabled;
                    }
                })
                .SetMinimumLevel(verbose ? LogLevel.Debug : LogLevel.Information));

            var paths = new ConfigurationPaths { AllowEmptyPages = listingSchemas || analysing };
            foreach (var (name, value) in StaticOptions(args))
            {
                paths.StaticOverrides[name] = value;
            }

            services.AddCreatioAutoTests(root, paths);

            await using var provider = services.BuildServiceProvider();

            // the site: --env, else the project.json's environment, else the env config (S62-T06 row 6); before any service reads it
            var siteSource = EnvironmentSelection.Apply(provider.GetRequiredService<FrameworkConfiguration>().Environment, GetOption(args, "--env"), GetOption(args, "--project"));
            if (args.Contains("--trace"))
            {
                provider.GetRequiredService<RunSettings>().Trace = true;
            }

            if (args.Contains("--timings"))
            {
                provider.GetRequiredService<RunSettings>().Timings = true;
            }

            if (listingSchemas)
            {
                return await ListSchemasAsync(provider, cli).ConfigureAwait(false);
            }

            if (analysing)
            {
                return await AnalyseAsync(provider, cli).ConfigureAwait(false);
            }

            var runner = provider.GetRequiredService<TestRunner>();

            // '--package <Pkg>': the cases of <workspace>/tests/<Pkg>/{integration,e2e} only, with dotnet test of unit/ first
            var package = GetOption(args, "--package");
            string? packageFolder = null;
            if (package is not null)
            {
                var configuration = provider.GetRequiredService<FrameworkConfiguration>();
                packageFolder = PackageRun.FindFolder(package, GetOption(args, "--project"), configuration.CasesFolders.Concat(configuration.ProcessCasesFolders))
                                ?? throw new InvalidOperationException("package " + package + " has no tests/" + package + "/e2e or /integration folder in the env config; " +
                                                                       "give --project <project.json> or run project.py sync --project <project.json>.");
                PackageRun.Use(configuration, packageFolder);
            }

            return validateOnly
                ? Validate(runner, filter)
                : await RunAsync(provider, runner, filter,
                    analyseFirst || analyseOnly, analyseOnly, GetOption(args, "--task-folder"), GetOption(args, "--task"), package, packageFolder, siteSource).ConfigureAwait(false);
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine("The run could not start: " + ex.Message);
            return 2;
        }
    }

    private const string SchemasUsage =
        "usage: schemas [<text>] [--entity <Object>] [--classic] [--list-pages]   (creatio-tests --help)";

    /// <summary>Lists the instance's page schemas, or the schemas bound to one object, and the address that opens each.</summary>
    private static async Task<int> ListSchemasAsync(IServiceProvider provider, CliArguments cli)
    {
        var term = cli.Argument ?? cli.Option("--filter");
        var suffix = cli.Has("--list-pages")
            ? SchemaDiscoveryService.ListPageSuffix
            : SchemaDiscoveryService.FormPageSuffix;

        var discovery = provider.GetRequiredService<SchemaDiscoveryService>();
        var entity = cli.Option("--entity");
        var schemas = entity is not null
            ? await discovery.FindByEntityAsync(entity, cli.Has("--classic"), term).ConfigureAwait(false)
            : cli.Has("--classic")
                ? await discovery.FindClassicAsync(term).ConfigureAwait(false)
                : await discovery.FindAsync(term, suffix).ConfigureAwait(false);

        if (schemas.Count == 0)
        {
            Console.WriteLine("No page schema matched.");
            return 0;
        }

        Console.WriteLine(schemas.Count + " page schema(s):");
        Console.WriteLine();

        foreach (var schema in schemas)
        {
            Console.WriteLine("  " + schema.Name + (schema.Kind is null ? string.Empty : "  [" + schema.Kind + "]"));
            Console.WriteLine("      " + schema.AddressTemplate);
        }

        return 0;
    }

    /// <summary>Describes one page and writes Configuration/pages/&lt;Name&gt;.json.</summary>
    private static async Task<int> AnalyseAsync(IServiceProvider provider, CliArguments cli)
    {
        var address = cli.Argument ?? cli.Option("--path");
        if (string.IsNullOrWhiteSpace(address))
        {
            Console.Error.WriteLine("analyse needs a page address: analyse \"/0/Shell/#Card/Contacts_FormPage/edit/<id>\"");
            return 2;
        }

        var addressError = CreatioAutoTests.Analysis.PagePath.AddressError(address);
        if (addressError is not null)
        {
            Console.Error.WriteLine(addressError);
            return 2;
        }

        var args = cli.Args;
        var service = provider.GetRequiredService<PageAnalysisService>();

        var (analysis, written) = await service.AnalyseAsync(
            address,
            pageName: GetOption(args, "--name"),
            user: GetOption(args, "--user"),
            keepMissing: !args.Contains("--drop-missing"),
            includeHidden: args.Contains("--include-hidden"),
            walkTabs: !args.Contains("--active-tab-only"),
            dryRun: args.Contains("--dry-run")).ConfigureAwait(false);

        Console.WriteLine();
        Console.WriteLine("page:   " + analysis.PageName);
        Console.WriteLine("type:   " + analysis.Generation.Name() + (analysis.Schema is null ? string.Empty : " (" + analysis.Schema + ")"));
        Console.WriteLine("url:    " + analysis.Url);
        Console.WriteLine("record: " + (analysis.RecordId ?? "(none)"));
        Console.WriteLine("found:  " + analysis.Elements.Count + " addressable control(s)");

        foreach (var group in analysis.ByType)
        {
            Console.WriteLine($"        {group.Count(),3}  {group.Key}");
        }

        var tabs = analysis.Elements.Where(e => e.Type == "Tab").Select(e => e.Code).ToArray();
        Console.WriteLine("tabs:   " + (tabs.Length == 0 ? "none" : string.Join(", ", tabs)));

        // Which controls are writable decides what a test can actually do with the page, and it is
        // not in the configuration file, so it is only ever visible here.
        if (args.Contains("--list"))
        {
            Console.WriteLine();
            Console.WriteLine($"{"type",-10} {"code",-38} {"label",-26} flags");
            Console.WriteLine(new string('-', 96));

            foreach (var element in analysis.Elements)
            {
                var flags = string.Join(",", new[]
                {
                    element.Required ? "required" : null,
                    element.ReadOnly ? "readonly" : null,
                    element.Visible ? null : "hidden",
                }.Where(f => f is not null));

                var label = element.Label.Length > 26 ? element.Label[..26] : element.Label;
                Console.WriteLine($"{element.Type,-10} {element.Code,-38} {label,-26} {flags}");
            }
        }

        Console.WriteLine();
        Console.WriteLine(args.Contains("--dry-run") ? "dry run: nothing was written" : "wrote " + written.FilePath);

        if (written.NoLongerOnPage.Count > 0)
        {
            var verb = written.KeptMissing ? "kept" : "dropped";
            Console.WriteLine();
            Console.WriteLine(written.NoLongerOnPage.Count + " configured entry(ies) not on the page, " + verb + ":");
            foreach (var entry in written.NoLongerOnPage)
            {
                Console.WriteLine($"  {entry.Type,-10} {entry.Code}");
            }
        }

        if (written.Pinned.Count > 0)
        {
            Console.WriteLine();
            Console.WriteLine(written.Pinned.Count + " pinned entry(ies) left untouched:");
            foreach (var entry in written.Pinned)
            {
                Console.WriteLine($"  {entry.Type,-10} {entry.Code}");
            }
        }

        // A pinned entry has already had its decision made; it is not still open.
        var pinnedCodes = written.Pinned.Select(e => e.Code).ToHashSet(StringComparer.Ordinal);
        var uncertain = analysis.Uncertain.Where(e => !pinnedCodes.Contains(e.Code)).ToArray();
        if (uncertain.Length > 0)
        {
            Console.WriteLine();
            Console.WriteLine(uncertain.Length + " control(s) need a human decision:");
            foreach (var element in uncertain)
            {
                Console.WriteLine("  " + element.Code + ": " + element.Uncertainty);
            }
        }

        var presenceOnly = analysis.PresenceOnly.Where(e => !pinnedCodes.Contains(e.Code)).ToArray();
        if (presenceOnly.Length > 0)
        {
            Console.WriteLine();
            Console.WriteLine(presenceOnly.Length + " control(s) are read-only and empty, so only their presence can be asserted:");
            foreach (var element in presenceOnly)
            {
                Console.WriteLine($"  {element.Type,-10} {element.Code,-38} {element.Label}");
            }
        }

        if (analysis.UnknownControls.Count > 0)
        {
            Console.WriteLine();
            Console.WriteLine(analysis.UnknownControls.Count + " control(s) have no element type yet:");
            foreach (var control in analysis.UnknownControls)
            {
                Console.WriteLine($"  {control.HostTag,-34} {control.Code}");
            }
        }

        return 0;
    }

    private static async Task<int> RunAsync(
        IServiceProvider provider,
        TestRunner runner,
        string? filter,
        bool runAnalysis,
        bool analysisOnly,
        string? taskFolder,
        string? taskId,
        string? package,
        string? packageFolder,
        string? siteSource)
    {
        // The env config is shared by every checkout's runs: the first line says which site this run hits, and from where when not the config.
        Console.WriteLine(runner.SiteLine);
        var unit = packageFolder is null ? default : await PackageRun.RunUnitAsync(packageFolder).ConfigureAwait(false);
        var result = await runner
            .RunAsync(filter, runAnalysis ? true : null, analysisOnly)
            .ConfigureAwait(false);
        result.Warnings.AddRange(provider.GetRequiredService<FrameworkConfiguration>().Warnings);
        if (packageFolder is not null)
        {
            result.Head.Add("package: " + package + " (" + packageFolder + ")");
            result.Head.AddRange(unit.Lines);
            result.Head.AddRange(PackageRun.TierLines(result, packageFolder, provider.GetRequiredService<FrameworkConfiguration>().Environment));
            result.UnitFailed = unit.Failed;
        }

        await provider.GetRequiredService<IReportWriter>().WriteAsync(result).ConfigureAwait(false);

        if (taskFolder is not null)
        {
            var evidence = new EvidenceWriter(taskFolder, taskId);
            await evidence.WriteAsync(result).ConfigureAwait(false);
            evidence.Written.ForEach(f => Console.WriteLine("evidence: " + f));
        }
        else if (taskId is not null)
        {
            Console.Error.WriteLine("--task names the task in the evidence; give --task-folder <dir> to write it.");
        }

        Console.WriteLine();
        Console.WriteLine(TextReportWriter.Render(result));

        return result.Success ? 0 : 1;
    }

    /// <summary>Runs the validation pass only: useful as a fast pre-commit or CI lint step.</summary>
    private static int Validate(TestRunner runner, string? filter)
    {
        var files = runner.DiscoverTestFiles(filter).Concat(runner.DiscoverProcessFiles(filter)).ToList();
        var failed = 0;
        var gaps = 0;

        foreach (var file in files)
        {
            var plan = runner.Validate(file);

            foreach (var warning in plan.Warnings)
            {
                Console.WriteLine("warning: " + warning.Message);
            }

            // a framework gap is listed, not counted: the case says what the DSL cannot express yet
            if (plan.FrameworkGap is not null)
            {
                gaps++;
                Console.WriteLine("gap   " + plan.TestName + ": " + plan.FrameworkGap);
                continue;
            }

            if (plan.IsValid)
            {
                Console.WriteLine("ok    " + plan.TestName + " (" + plan.Steps.Count + " commands)");
                continue;
            }

            failed++;
            Console.WriteLine("FAIL  " + plan.TestName);
            Console.WriteLine(plan.DescribeIssues());
        }

        Console.WriteLine();
        Console.WriteLine(files.Count + " case(s) checked, " + failed + " with problems" + (gaps > 0 ? ", " + gaps + " not runnable (framework gaps)." : "."));

        return failed == 0 ? 0 : 1;
    }

    /// <summary>Every <c>--static name=value</c> of the command line (the value may hold '=').</summary>
    private static IEnumerable<(string Name, string Value)> StaticOptions(string[] args)
    {
        for (var i = 0; i < args.Length; i++)
        {
            if (args[i] != "--static")
            {
                continue;
            }

            var text = i + 1 < args.Length ? args[i + 1] : "";
            var at = text.IndexOf('=');
            if (at < 1)
            {
                throw new ArgumentException("--static takes name=value, found '" + text + "'.");
            }

            yield return (text[..at], text[(at + 1)..]);
        }
    }

    private static string? GetOption(string[] args, string name)
    {
        var index = Array.IndexOf(args, name);
        return index >= 0 && index + 1 < args.Length ? args[index + 1] : null;
    }

    private static void PrintUsage()
    {
        Console.WriteLine("creatio-tests - runs .act test cases against a Creatio instance");
        Console.WriteLine();
        Console.WriteLine("  schemas [<text>]        list this instance's Freedom UI page schemas");
        Console.WriteLine("      --list-pages         list section pages instead of form pages");
        Console.WriteLine("      --classic            list Classic UI pages (…Page, …PageV2) instead");
        Console.WriteLine("      --entity <Object>    the schemas bound to the object: form and list pages; with --classic the section,");
        Console.WriteLine("                           the cards and the details (<text> narrows either list)");
        Console.WriteLine();
        Console.WriteLine("  The command is the first word; global options (--root, --static ...) may come before it.");
        Console.WriteLine();
        Console.WriteLine("  analyse \"<page path>\"   describe a page and write Configuration/pages/<Name>.json");
        Console.WriteLine("                          a #CardModuleV2/<Schema> address is analysed as a Classic UI page");
        Console.WriteLine("      --name <name>        page name for the DSL; defaults to the schema in the path");
        Console.WriteLine("      --user <username>    user to open the page as; defaults to the first configured");
        Console.WriteLine("      --drop-missing       remove configured entries the page no longer renders");
        Console.WriteLine("      --include-hidden     keep controls that are not currently visible");
        Console.WriteLine("      --active-tab-only    do not open the other tabs while analysing");
        Console.WriteLine("      --list               list every control found, with its flags");
        Console.WriteLine("      --dry-run            report findings, write nothing");
        Console.WriteLine();
        Console.WriteLine("  --root <dir>       working directory holding Configuration/ and Cases/");
        Console.WriteLine("  --filter <text>    run only cases whose file name contains <text>");
        Console.WriteLine("  --package <Pkg>    run the package's tests folders: dotnet test of tests/<Pkg>/unit, then tests/<Pkg>/integration and");
        Console.WriteLine("                     tests/<Pkg>/e2e only; one report with a line per tier (with --validate-only: those folders only)");
        Console.WriteLine("  --project <file>   project.json: its package.workspace holds tests/<Pkg> (else the env config's folders name it);");
        Console.WriteLine("                     its environment (url, login, password, clioName) is the site of the run unless --env names one");
        Console.WriteLine("  --env <clio name>  the site of the run from clio's environments (address, login, password); wins over --project");
        Console.WriteLine("  --validate-only    check the cases without opening a browser");
        Console.WriteLine("  --task-folder <dir> write evidence/<AC>-report-N.txt and .table.md per case into a task folder");
        Console.WriteLine("  --task <id>        the task id written at the top of each evidence file");
        Console.WriteLine("  --analyse          run the analysis scripts first, then the cases");
        Console.WriteLine("  --analyse-only     run the analysis scripts and stop");
        Console.WriteLine("  --static <n>=<v>   a static value for this run (repeatable), e.g. --static ShipmentId=<id>; wins over static.values.json");
        Console.WriteLine("  --trace            record a Playwright trace per case: Reports/traces/<case>-<user>.zip (playwright show-trace)");
        Console.WriteLine("  --verbose          debug level logging");
        Console.WriteLine("  --timings          include the duration of every executed step in the report");
        Console.WriteLine("  --help, -h         this text");
        Console.WriteLine();
        Console.WriteLine("Exit codes: 0 success, 1 test failures, 2 the run could not start.");
    }
}
