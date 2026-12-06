using CreatioAutoTests.Tests.Support;
using CreatioAutoTests.Configuration;
using Microsoft.Extensions.Logging.Abstractions;

namespace CreatioAutoTests.Tests;

[TestFixture]
public sealed class ConfigurationLoaderTests
{
    private string _fixtureDirectory = null!;

    [SetUp]
    public void SetUp()
    {
        _fixtureDirectory = Path.Combine(TestContext.CurrentContext.WorkDirectory, Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(_fixtureDirectory);
    }

    [TearDown]
    public void TearDown() => Directory.Delete(_fixtureDirectory, recursive: true);

    [Test]
    public void A_missing_required_file_throws_with_the_full_path_in_the_message()
    {
        var loader = new ConfigurationLoader(_fixtureDirectory);
        var error = Assert.Throws<FileNotFoundException>(() => loader.Load<Fixture>("missing.json"))!;

        Assert.That(error.Message, Does.Contain(loader.Resolve("missing.json")));
    }

    [Test]
    public void Folders_written_relative_are_relative_to_the_root_not_to_the_working_directory()
    {
        var configuration = Path.Combine(_fixtureDirectory, "Configuration");
        Directory.CreateDirectory(Path.Combine(configuration, "pages"));
        File.WriteAllText(Path.Combine(configuration, "creatio.env.config.json"),
            "{\"BaseUrl\":\"http://x\",\"Users\":[{\"Username\":\"u\",\"Password\":\"p\"}],\"AnalysisFolders\":[\"./Analysis\"]}");
        File.WriteAllText(Path.Combine(configuration, "creatio.site.config.json"), "{}");
        File.WriteAllText(Path.Combine(configuration, "pages", "P.json"),
            "{\"name\":\"P\",\"url\":\"/p\",\"type\":\"FreedomUI\",\"elements\":[{\"code\":\"Name\",\"label\":\"\",\"type\":\"Text\"}]}");

        var loaded = FrameworkConfiguration.Load(_fixtureDirectory, CreatioAutoTests.Frontend.Registry.UiElementRegistry.Discover(typeof(FrameworkConfiguration).Assembly));

        Assert.That(loaded.CasesFolders, Is.EqualTo(new[] { Path.Combine(_fixtureDirectory, "Cases") }));
        Assert.That(loaded.AnalysisFolders, Is.EqualTo(new[] { Path.Combine(_fixtureDirectory, "Analysis") }));
        Assert.That(loaded.RunSettings.ReportsDirectory, Is.EqualTo(Path.Combine(_fixtureDirectory, "Reports")));
        Assert.That(loaded.RunSettings.TestDataDirectory, Is.EqualTo(Path.Combine(_fixtureDirectory, "TestData")));
    }

    [Test]
    public void A_root_written_relative_is_resolved_and_the_pages_directory_sits_under_it()
    {
        var configuration = Path.Combine(_fixtureDirectory, "Configuration");
        Directory.CreateDirectory(configuration);
        File.WriteAllText(Path.Combine(configuration, "creatio.env.config.json"),
            "{\"BaseUrl\":\"http://x\",\"Users\":[{\"Username\":\"u\",\"Password\":\"p\"}]}");
        File.WriteAllText(Path.Combine(configuration, "creatio.site.config.json"), "{}");

        var relative = Path.GetRelativePath(Directory.GetCurrentDirectory(), _fixtureDirectory);
        var loaded = FrameworkConfiguration.Load(relative, CreatioAutoTests.Frontend.Registry.UiElementRegistry.Discover(typeof(FrameworkConfiguration).Assembly),
            new ConfigurationPaths { AllowEmptyPages = true });

        Assert.That(loaded.PagesDirectoryPath, Is.EqualTo(Path.Combine(_fixtureDirectory, "Configuration", "pages")));
    }

    [Test]
    public async Task The_analyse_command_writes_the_page_file_under_the_root_not_the_working_directory()
    {
        var configuration = Path.Combine(_fixtureDirectory, "Configuration");
        Directory.CreateDirectory(configuration);
        File.WriteAllText(Path.Combine(configuration, "creatio.env.config.json"),
            "{\"BaseUrl\":\"http://x\",\"Users\":[{\"Username\":\"u\",\"Password\":\"p\"}]}");
        File.WriteAllText(Path.Combine(configuration, "creatio.site.config.json"), "{}");
        var loaded = FrameworkConfiguration.Load(_fixtureDirectory, CreatioAutoTests.Frontend.Registry.UiElementRegistry.Discover(typeof(FrameworkConfiguration).Assembly),
            new ConfigurationPaths { AllowEmptyPages = true });
        var registry = CreatioAutoTests.Frontend.Registry.UiElementRegistry.Discover(typeof(FrameworkConfiguration).Assembly);
        var command = new CreatioAutoTests.Commands.AnalyseCommand(
            new CreatioAutoTests.Analysis.PageAnalyzer(registry, NullLogger<CreatioAutoTests.Analysis.PageAnalyzer>.Instance),
            new CreatioAutoTests.Analysis.ClassicPageAnalyzer(registry, NullLogger<CreatioAutoTests.Analysis.ClassicPageAnalyzer>.Instance),
            new CreatioAutoTests.Analysis.PageConfigWriter(NullLogger<CreatioAutoTests.Analysis.PageConfigWriter>.Instance),
            loaded);
        var parsed = new CreatioAutoTests.Execution.ScriptParser().Parse(new[] { "analyse \"/0/Shell/#Card/Contacts_FormPage\" ContactForm" }).Single();
        var step = new CreatioAutoTests.Execution.ExecutionStep(parsed,
            new CreatioAutoTests.Commands.CommandRegistration("analyse", typeof(CreatioAutoTests.Commands.AnalyseCommand), typeof(CreatioAutoTests.Validation.Validators.NoArgumentsValidator), Array.Empty<Type>(), null),
            Array.Empty<CreatioAutoTests.Validation.ResolvedTarget>());
        var context = new CreatioAutoTests.Commands.CommandContext(step, Array.Empty<CreatioAutoTests.Frontend.IUiElement>(),
            new FakeExecutionSession { Page = PageStub.Create() }, NullLogger.Instance);
        var strayDirectory = Path.Combine(Directory.GetCurrentDirectory(), "Configuration", "pages", "ContactForm.json");
        var strayExisted = File.Exists(strayDirectory);

        await command.ExecuteAsync(context);

        Assert.That(File.Exists(Path.Combine(loaded.PagesDirectoryPath, "ContactForm.json")), Is.True);
        Assert.That(File.Exists(strayDirectory), Is.EqualTo(strayExisted));
    }

    [TestCase("analyse \"/0/Shell/#CardModuleV2/UsrOrder_Page/edit/$O\"", "/0/Shell/#CardModuleV2/UsrOrder_Page", false)]
    [TestCase("analyse \"/0/Shell/#CardModuleV2/UsrOrder_Page/edit/$O\"", "/0/Shell/#CardModuleV2/UsrOrder_Page/edit/5d2a1c3e-0000-4000-8000-000000000001", true)]
    public void The_analyse_address_resolves_its_variables_or_drops_them(string line, string expected, bool hasVariable)
    {
        var session = new FakeExecutionSession();
        if (hasVariable)
        {
            session.Variables["O"] = "5d2a1c3e-0000-4000-8000-000000000001";
        }

        var parsed = new CreatioAutoTests.Execution.ScriptParser().Parse(new[] { line }).Single();
        var step = new CreatioAutoTests.Execution.ExecutionStep(parsed,
            new CreatioAutoTests.Commands.CommandRegistration("analyse", typeof(CreatioAutoTests.Commands.AnalyseCommand), typeof(CreatioAutoTests.Validation.Validators.NoArgumentsValidator), Array.Empty<Type>(), null),
            Array.Empty<CreatioAutoTests.Validation.ResolvedTarget>());
        var context = new CreatioAutoTests.Commands.CommandContext(step, Array.Empty<CreatioAutoTests.Frontend.IUiElement>(), session, NullLogger.Instance);

        Assert.That(CreatioAutoTests.Commands.AnalyseCommand.ResolveAddress(context), Is.EqualTo(expected));
    }

    /// <summary>A page that answers every call with an empty result: enough for the analyser to run to the end offline.</summary>
    private class PageStub : System.Reflection.DispatchProxy
    {
        public static Microsoft.Playwright.IPage Create() => Create<Microsoft.Playwright.IPage, PageStub>();

        private static object Nested(Type type) =>
            typeof(System.Reflection.DispatchProxy)
                .GetMethods(System.Reflection.BindingFlags.Public | System.Reflection.BindingFlags.Static)
                .Single(m => m.Name == "Create" && m.GetGenericArguments().Length == 2)
                .MakeGenericMethod(type, typeof(PageStub)).Invoke(null, null)!;

        protected override object? Invoke(System.Reflection.MethodInfo? method, object?[]? args)
        {
            var type = method!.ReturnType;
            if (type == typeof(Task))
            {
                return Task.CompletedTask;
            }

            if (type.IsGenericType && type.GetGenericTypeDefinition() == typeof(Task<>))
            {
                var inner = type.GetGenericArguments()[0];
                object? value = inner == typeof(System.Text.Json.JsonElement)
                    ? System.Text.Json.JsonDocument.Parse("{\"known\":[],\"unknown\":[]}").RootElement.Clone()
                    : inner == typeof(int[]) ? new[] { 0, 0 }
                    : inner.IsArray ? Array.CreateInstance(inner.GetElementType()!, 0)
                    : inner.IsValueType ? Activator.CreateInstance(inner) : null;
                return typeof(Task).GetMethod(nameof(Task.FromResult))!.MakeGenericMethod(inner).Invoke(null, new[] { value });
            }

            return type.IsInterface
                ? Nested(type)
                : type.IsValueType && type != typeof(void) ? Activator.CreateInstance(type) : null;
        }
    }

    [Test]
    public void Malformed_JSON_names_the_file_and_expected_type()
    {
        File.WriteAllText(Path.Combine(_fixtureDirectory, "broken.json"), "{");
        var error = Assert.Throws<InvalidOperationException>(() =>
            new ConfigurationLoader(_fixtureDirectory).Load<Fixture>("broken.json"))!;

        Assert.That(error.Message, Does.Contain("broken.json"));
        Assert.That(error.Message, Does.Contain(nameof(Fixture)));
    }

    [Test]
    public void Optional_files_default_and_permissive_JSON_is_accepted()
    {
        var loader = new ConfigurationLoader(_fixtureDirectory);
        Assert.That(loader.LoadOrDefault<Fixture>("absent.json").Name, Is.EqualTo(string.Empty));

        File.WriteAllText(Path.Combine(_fixtureDirectory, "fixture.json"), "{ // accepted\n \"name\": \"value\", }");
        Assert.That(loader.Load<Fixture>("fixture.json").Name, Is.EqualTo("value"));
    }

    [Test]
    public void A_stray_json_among_the_process_files_is_skipped_and_named()
    {
        var folder = Path.Combine(_fixtureDirectory, "integration");
        Directory.CreateDirectory(folder);
        File.WriteAllText(Path.Combine(folder, "UsrOrder_Process.json"), "{\"name\":\"UsrOrder_Process\"}");
        File.WriteAllText(Path.Combine(folder, "notes.json"), "just a note");
        File.WriteAllText(Path.Combine(folder, "fixture.json"), "{\"rows\":[]}");
        var loader = new ConfigurationLoader(_fixtureDirectory);

        var processes = loader.LoadProcesses("integration");

        Assert.That(processes.Select(p => p.Name), Is.EqualTo(new[] { "UsrOrder_Process" }));
        Assert.That(loader.Warnings, Has.Count.EqualTo(2));
        Assert.That(loader.Warnings[0], Does.StartWith("skipped " + Path.Combine("integration", "fixture.json") + ": no name"));
        Assert.That(loader.Warnings[1], Does.StartWith("skipped " + Path.Combine("integration", "notes.json") + ": not valid JSON: "));
    }

    [Test]
    public void Static_values_flatten_all_supported_scalar_types()
    {
        File.WriteAllText(Path.Combine(_fixtureDirectory, "values.json"),
            "{\"text\":\"x\",\"integer\":2,\"float\":2.5,\"yes\":true,\"no\":false,\"nothing\":null}");

        var values = new ConfigurationLoader(_fixtureDirectory).LoadStaticValues("values.json");

        Assert.That(values, Is.EqualTo(new Dictionary<string, string>
        {
            ["text"] = "x", ["integer"] = "2", ["float"] = "2.5", ["yes"] = "true", ["no"] = "false", ["nothing"] = ""
        }));
    }

    [Test]
    public void Static_overrides_of_a_run_win_over_the_file()
    {
        File.WriteAllText(Path.Combine(_fixtureDirectory, "static.json"), "{\"ShipmentId\":\"from-file\",\"Other\":\"kept\"}");
        File.WriteAllText(Path.Combine(_fixtureDirectory, "env.json"), "{\"BaseUrl\":\"http://x\",\"Users\":[{\"Username\":\"u\",\"Password\":\"p\"}]}");
        File.WriteAllText(Path.Combine(_fixtureDirectory, "site.json"), "{}");
        Directory.CreateDirectory(Path.Combine(_fixtureDirectory, "Configuration", "pages"));
        File.WriteAllText(Path.Combine(_fixtureDirectory, "Configuration", "pages", "P.json"),
            "{\"name\":\"P\",\"url\":\"/p\",\"type\":\"FreedomUI\",\"elements\":[{\"code\":\"Name\",\"label\":\"\",\"type\":\"Text\"}]}");
        var paths = new ConfigurationPaths { Environment = "env.json", Site = "site.json", StaticValues = "static.json" };
        paths.StaticOverrides["ShipmentId"] = "from-flag";
        paths.StaticOverrides["New"] = "added";

        var values = FrameworkConfiguration.Load(_fixtureDirectory, CreatioAutoTests.Frontend.Registry.UiElementRegistry.Discover(), paths).StaticValues;

        Assert.That(values, Is.EqualTo(new Dictionary<string, string> { ["ShipmentId"] = "from-flag", ["Other"] = "kept", ["New"] = "added" }));
    }

    private sealed class Fixture
    {
        public string Name { get; set; } = string.Empty;
    }
}
[TestFixture]
public sealed class PageDirectoryLoaderTests
{
    private string _root = null!;

    [SetUp]
    public void SetUp()
    {
        _root = Path.Combine(Path.GetTempPath(), "creatio-pages-" + Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(Path.Combine(_root, "pages"));
    }

    [TearDown]
    public void TearDown()
    {
        if (Directory.Exists(_root))
        {
            Directory.Delete(_root, recursive: true);
        }
    }

    private void WritePage(string fileName, string json) =>
        File.WriteAllText(Path.Combine(_root, "pages", fileName), json);

    private IReadOnlyList<PageDefinition> Load() =>
        new ConfigurationLoader(_root).LoadPages("pages");

    [Test]
    public void Each_file_contributes_one_page()
    {
        WritePage("a.json", """{ "name": "A", "url": "/a", "elements": [] }""");
        WritePage("b.json", """{ "name": "B", "url": "/b", "elements": [] }""");

        Assert.That(Load().Select(p => p.Name), Is.EquivalentTo(new[] { "A", "B" }));
    }

    [Test]
    public void Elements_inherit_the_page_they_are_declared_under()
    {
        WritePage("a.json",
            """{ "name": "A", "url": "/a", "elements": [ { "code": "Name", "label": "Name", "type": "Text" } ] }""");

        var page = Load().Single();

        Assert.That(page.Elements.Single().Page, Is.EqualTo("A"));
    }

    [Test]
    public void The_originating_file_is_remembered_so_errors_can_point_at_it()
    {
        WritePage("contact-form.json", """{ "name": "A", "url": "/a", "elements": [] }""");

        Assert.That(Load().Single().SourceFile, Is.EqualTo("contact-form.json"));
    }

    [Test]
    public void A_page_declared_in_two_files_is_rejected_and_both_files_are_named()
    {
        WritePage("first.json", """{ "name": "Same", "url": "/a", "elements": [] }""");
        WritePage("second.json", """{ "name": "Same", "url": "/b", "elements": [] }""");

        var error = Assert.Throws<InvalidOperationException>(
            () => ElementCatalog.Build(Load(), CatalogBuilder.Registry))!;

        Assert.That(error.Message, Does.Contain("first.json"));
        Assert.That(error.Message, Does.Contain("second.json"));
    }

    [Test]
    public void An_element_may_name_its_container_with_parent()
    {
        WritePage("a.json",
            """{ "name": "A", "url": "/a", "elements": [ { "code": "Name", "label": "Name", "type": "Text", "parent": "MainContainer" } ] }""");

        var catalog = ElementCatalog.Build(Load(), CatalogBuilder.Registry);

        Assert.That(catalog.Pages.Single().Elements.Single().Parent, Is.EqualTo("MainContainer"));
    }

    [Test]
    public void A_malformed_file_is_reported_with_its_path()
    {
        WritePage("broken.json", "{ this is not json }");

        var error = Assert.Throws<InvalidOperationException>(() => Load())!;

        Assert.That(error.Message, Does.Contain("broken.json"));
    }

    [Test]
    public void A_missing_directory_says_what_it_expected_to_find()
    {
        var error = Assert.Throws<DirectoryNotFoundException>(
            () => new ConfigurationLoader(_root).LoadPages("nowhere"))!;

        Assert.That(error.Message, Does.Contain("own .json file"));
    }

    [Test]
    public void An_empty_or_absent_directory_is_fine_for_a_command_that_reads_no_page()
    {
        Assert.That(new ConfigurationLoader(_root).LoadPages("pages", allowEmpty: true), Is.Empty);
        Assert.That(new ConfigurationLoader(_root).LoadPages("nowhere", allowEmpty: true), Is.Empty);
    }

    [Test]
    public void An_empty_directory_is_rejected()
    {
        Assert.Throws<InvalidOperationException>(() => Load());
    }
}
