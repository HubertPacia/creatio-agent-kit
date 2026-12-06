using CreatioAutoTests.Commands;
using CreatioAutoTests.Configuration;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Frontend.Classic.Composite;
using CreatioAutoTests.Runner;
using CreatioAutoTests.Session;
using CreatioAutoTests.Tests.Support;
using CreatioAutoTests.Validation;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging.Abstractions;

namespace CreatioAutoTests.Tests;

/// <summary>S62-T06: the rows of the ledgers the framework answers with a step or a fix that needs no browser to prove.</summary>
[TestFixture]
public sealed class LedgerRowTests
{
    private static readonly ProcessDefinition Order = new()
    {
        Name = "UsrOrder_Process",
        Parameters =
        {
            new ProcessParameter { Code = "Amount", Type = "Integer", Direction = "in" },
            new ProcessParameter { Code = "Order", Type = "Lookup", Direction = "in" },
        },
    };

    private static ExecutionPlan Validate(ElementCatalog catalog, params string[] lines)
    {
        var services = new ServiceCollection();
        services.AddSingleton<ValueCompatibilityPolicy>();
        return new ScriptValidator(CommandRegistry.Discover(), services.BuildServiceProvider()).Validate("p", "p.act",
            new ScriptParser().Parse(new[] { "use tester" }.Concat(lines).ToArray()),
            new ValidationContext(catalog, new Dictionary<string, string>(), new[] { "tester" }, new Dictionary<string, ObjectDefinition>())
            {
                Processes = new Dictionary<string, ProcessDefinition>(StringComparer.OrdinalIgnoreCase) { [Order.Name] = Order },
            });
    }

    private static Task Execute(ExecutionPlan plan, FakeExecutionSession session, ICommand command) =>
        command.ExecuteAsync(new CommandContext(plan.Steps[^1], Array.Empty<IUiElement>(), session, NullLogger.Instance));

    [Test]
    public async Task Row9_start_substitutes_the_alias_of_an_insert()
    {
        var plan = Validate(CatalogBuilder.Default(), "insert UsrOrder as B set UsrName=x", "remember-record UsrOrder UsrName=x as $n",
            "start UsrOrder_Process with Order=$B;Amount=$n");
        Assert.That(plan.IsValid, Is.True, plan.DescribeIssues());
        IReadOnlyDictionary<string, string>? sent = null;
        var session = new FakeExecutionSession { OnStart = (name, values) => { sent = values; return new ProcessRunResult(name, "id", true, null, new Dictionary<string, string>()); } };
        session.Variables["B"] = "5d2a1c3e-0000-4000-8000-000000000001";
        session.Variables["n"] = "7";

        await Execute(plan, session, new StartCommand());

        Assert.That(sent!["Order"], Is.EqualTo("5d2a1c3e-0000-4000-8000-000000000001"));
        Assert.That(sent["Amount"], Is.EqualTo("7"));
        Assert.That(Validate(CatalogBuilder.Default(), "start UsrOrder_Process with Order=$Nope").IsValid, Is.False, "an undefined name");
    }

    [Test]
    public async Task Row7_the_element_log_is_read_ten_runs_at_a_time()
    {
        var runs = Enumerable.Range(1, 23).Select(i => (IReadOnlyDictionary<string, string>)new Dictionary<string, string>
            { ["Id"] = $"5d2a1c3e-0000-4000-8000-{i:D12}", ["CompleteDate"] = "", ["ErrorDescription"] = "" }).ToArray();
        var filters = new List<string>();
        var session = new FakeExecutionSession
        {
            OnQuery = (entity, _, filter, _) =>
            {
                if (entity == "SysProcessElementLog")
                {
                    filters.Add(filter);
                    return filter.Contains("000000000023")
                        ? new[] { (IReadOnlyDictionary<string, string>)new Dictionary<string, string> { ["Caption"] = "Status", ["CompleteDate"] = "2026-11-21T09:00:00Z", ["ErrorDescription"] = "" } }
                        : Array.Empty<IReadOnlyDictionary<string, string>>();
                }

                return filter.StartsWith("StartDate ge 2000") ? runs.Take(1).ToArray() : runs;
            },
        };
        var plan = Validate(CatalogBuilder.Default(), "check-process UsrOrder_Process step \"Status\" completed");

        await Execute(plan, session, new CheckProcessCommand());

        Assert.That(filters, Has.Count.EqualTo(3));
        Assert.That(filters.Max(f => f.Split(" or ").Length), Is.EqualTo(CheckProcessCommand.RunsPerQuery));
    }

    [Test]
    public void Row8_the_runs_of_a_version_replaced_twice_count()
    {
        Assert.That(CheckProcessCommand.ProcessFilter("UsrOrder_Process"),
            Does.Contain("SysSchema/Parent/Name eq 'UsrOrder_Process'").And.Contain("SysSchema/Parent/Parent/Name eq 'UsrOrder_Process'"));
    }

    [Test]
    public async Task Row2_on_a_page_in_dialog_binds_it_to_the_modal()
    {
        var catalog = CatalogBuilder.Build(CatalogBuilder.Element("Name", "Text"), CatalogBuilder.Element("UsrComment", "Text", "UsrOrderModalPage"));
        var plan = Validate(catalog, "open TestPage", "on UsrOrderModalPage in dialog", "set UsrComment \"x\"");
        Assert.That(plan.IsValid, Is.True, plan.DescribeIssues());
        var session = new FakeExecutionSession();

        await new OnCommand().ExecuteAsync(new CommandContext(plan.Steps[2], Array.Empty<IUiElement>(), session, NullLogger.Instance));

        Assert.That(session.Navigations, Is.EqualTo(new[] { "on UsrOrderModalPage in dialog" }));
        Assert.That(Validate(catalog, "open TestPage", "on UsrOrderModalPage in modal").IsValid, Is.False);
        Assert.That(Validate(catalog, "open TestPage", "on UsrOrderModalPage dialog").IsValid, Is.False);
    }

    [TestCase("select-in-dialog \"Supervisor\" search \"Superv\"", true)]
    [TestCase("select-in-dialog \"Supervisor; Sales\"", true)]
    [TestCase("select-in-dialog \"Supervisor\" search", false)]
    [TestCase("select-in-dialog \"Supervisor\" find \"x\"", false)]
    [TestCase("select-in-dialog \"Supervisor\" search \"\"", false)]
    public void Row3_select_in_dialog_takes_a_search_text(string line, bool valid) =>
        Assert.That(Validate(CatalogBuilder.Default(), "open TestPage", line).IsValid, Is.EqualTo(valid), line);

    [TestCase("In progress > Cancel order", "In progress", "Cancel order")]
    [TestCase("Done>Cancelled", null, null)]
    [TestCase("In progress > ", null, null)]
    [TestCase("Done", null, null)]
    public void Row5_a_stage_menu_item_is_written_stage_then_item(string value, string? stage, string? item)
    {
        var path = CasesBar.MenuPath(value);
        Assert.That(path?.Stage, Is.EqualTo(stage));
        Assert.That(path?.Item, Is.EqualTo(item));
    }

    [Test]
    public void Row14_a_classic_checkbox_answers_editable()
    {
        var page = new PageDefinition
        {
            Name = "UsrOrderClassic", Url = "/0/Shell/#CardModuleV2/UsrOrder1Page", Type = "ClassicUI", Schema = "UsrOrder1Page", SourceFile = "x.json",
            Elements = { new ElementDefinition { Code = "UsrActive", Type = "Boolean", Label = "Active", Page = "UsrOrderClassic" } },
        };
        var plan = Validate(CatalogBuilder.BuildPages(page), "open UsrOrderClassic", "check UsrActive is editable", "check UsrActive is not editable");
        Assert.That(plan.IsValid, Is.True, plan.DescribeIssues());
    }

    [Test]
    public async Task Row10_insert_with_file_writes_the_content_after_the_record()
    {
        var folder = Directory.CreateTempSubdirectory("act-data-").FullName;
        try
        {
            File.WriteAllText(Path.Combine(folder, "UsrTest_invoice.txt"), "content");
            File.WriteAllText(Path.Combine(folder, "empty.txt"), string.Empty);
            ExecutionPlan Plan(string line)
            {
                var services = new ServiceCollection();
                services.AddSingleton<ValueCompatibilityPolicy>();
                return new ScriptValidator(CommandRegistry.Discover(), services.BuildServiceProvider()).Validate("p", "p.act",
                    new ScriptParser().Parse(new[] { "use tester", "insert UsrOrder as O set UsrName=x", line }),
                    new ValidationContext(CatalogBuilder.Default(), new Dictionary<string, string>(), new[] { "tester" }, new Dictionary<string, ObjectDefinition>())
                    { TestDataDirectory = folder });
            }

            var plan = Plan("insert UsrOrderFile as F set UsrOrder=$O;file=UsrTest_invoice.txt");
            Assert.That(plan.IsValid, Is.True, plan.DescribeIssues());
            Assert.That(Plan("insert UsrOrderFile as F set UsrOrder=$O;file=empty.txt").DescribeIssues(), Does.Contain("empty"));
            Assert.That(Plan("insert UsrOrderFile as F set UsrOrder=$O;file=missing.txt").DescribeIssues(), Does.Contain("no file"));
            Assert.That(Plan("insert UsrOrderFile as F set UsrOrder=$O;file=../x.txt").DescribeIssues(), Does.Contain("leaves"));

            var session = new FakeExecutionSession { Settings = new RunSettings { TestDataDirectory = folder } };
            session.Variables["O"] = "5d2a1c3e-0000-4000-8000-000000000001";
            await Execute(plan, session, new InsertCommand());

            Assert.That(session.Writes.Single(), Does.Contain("insert UsrOrderFile").And.Contain("TypeId=" + Validation.Validators.InsertCommandFile.FileTypeId)
                .And.Contain("Name=UsrTest_invoice.txt").And.Not.Contain("file="));
            Assert.That(session.DataPuts.Single().Entity, Is.EqualTo("UsrOrderFile"));
            Assert.That(System.Text.Encoding.UTF8.GetString(session.DataPuts.Single().Content), Is.EqualTo("content"));
        }
        finally
        {
            Directory.Delete(folder, true);
        }
    }

    [Test]
    public void Row6_the_site_comes_from_env_then_project_then_config()
    {
        var folder = Directory.CreateTempSubdirectory("act-env-").FullName;
        try
        {
            var clio = Path.Combine(folder, "appsettings.json");
            File.WriteAllText(clio, "{\"Environments\":{\"dev\":{\"Uri\":\"https://dev.example.com\",\"Login\":\"Supervisor\",\"Password\":\"p1\"}}}");
            var project = Path.Combine(folder, "project.json");
            File.WriteAllText(project, "{\"environment\":{\"clioName\":\"dev\",\"url\":\"https://dev.example.com/project\",\"login\":\"UsrTester\",\"password\":\"p2\",\"mayBreak\":true}}");
            EnvironmentConfig Config() => new()
            {
                BaseUrl = "https://config.example.com", ClioEnvironment = "cfg", AllowDevOnly = true,
                Users = { new UserCredentials { Username = "Supervisor", Password = "old" }, new UserCredentials { Username = "UsrOther", Password = "o" } },
            };

            var byEnv = Config();
            Assert.That(EnvironmentSelection.Apply(byEnv, "dev", project, clio), Is.EqualTo("--env dev"));
            Assert.That((byEnv.BaseUrl, byEnv.ClioEnvironment, byEnv.AllowDevOnly, byEnv.Users[0].Password, byEnv.Users.Count),
                Is.EqualTo(("https://dev.example.com", "dev", false, "p1", 2)));

            var byProject = Config();
            Assert.That(EnvironmentSelection.Apply(byProject, null, project, clio), Is.EqualTo("--project " + project));
            Assert.That((byProject.BaseUrl, byProject.ClioEnvironment, byProject.AllowDevOnly, byProject.Users[0].Username, byProject.Users.Count),
                Is.EqualTo(("https://dev.example.com/project", "dev", true, "UsrTester", 3)));

            var byConfig = Config();
            Assert.That(EnvironmentSelection.Apply(byConfig, null, null, clio), Is.Null);
            Assert.That(byConfig.BaseUrl, Is.EqualTo("https://config.example.com"));

            Assert.That(() => EnvironmentSelection.Apply(Config(), "nope", null, clio), Throws.InvalidOperationException.With.Message.Contains("no environment of that name"));
        }
        finally
        {
            Directory.Delete(folder, true);
        }
    }
}
