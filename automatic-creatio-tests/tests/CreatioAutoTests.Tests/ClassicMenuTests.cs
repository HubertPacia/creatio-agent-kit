using CreatioAutoTests.Commands;
using CreatioAutoTests.Configuration;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Frontend.Classic.Composite;
using CreatioAutoTests.Tests.Support;
using CreatioAutoTests.Validation;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging.Abstractions;

namespace CreatioAutoTests.Tests;

/// <summary>S63-T01: 'menu', 'row-action', 'upload' on a Classic files detail and 'end cancel-runs' - parsing and validation; the clicks are proved live.</summary>
[TestFixture]
public sealed class ClassicMenuTests
{
    private static readonly PageDefinition Page = new()
    {
        Name = "UsrContactClassic", Url = "/0/Shell/#CardModuleV2/ContactPageV2", Type = "ClassicUI", Schema = "ContactPageV2", SourceFile = "x.json",
        Elements =
        {
            new ElementDefinition { Code = "actions", Type = "Button", Label = "Actions", Page = "UsrContactClassic" },
            new ElementDefinition { Code = "Activities", Type = "Detail", Label = "Activities", Page = "UsrContactClassic", Extra = new() { ["name"] = Json("\"ActivityDetailV2\""), ["columns"] = Json("[\"Title\",\"Start\"]") } },
            new ElementDefinition { Code = "Dear", Type = "Text", Label = "Dear", Page = "UsrContactClassic" },
        },
    };

    private static System.Text.Json.JsonElement Json(string json) => System.Text.Json.JsonDocument.Parse(json).RootElement.Clone();

    private static ExecutionPlan Validate(string? testData, params string[] lines)
    {
        var services = new ServiceCollection();
        services.AddSingleton<ValueCompatibilityPolicy>();
        return new ScriptValidator(CommandRegistry.Discover(), services.BuildServiceProvider()).Validate("p", "p.act",
            new ScriptParser().Parse(new[] { "use tester", "open UsrContactClassic" }.Concat(lines).ToArray()),
            new ValidationContext(CatalogBuilder.BuildPages(Page), new Dictionary<string, string>(), new[] { "tester" }, new Dictionary<string, ObjectDefinition>())
            {
                TestDataDirectory = testData,
            });
    }

    [TestCase("menu actions \"Run process\" \"UsrClassicProbe_Process\"")]
    [TestCase("menu actions \"New contact (UsrClassic)\"")]
    [TestCase("menu Activities \"Sort by\" \"Title\"")]
    public void Menu_takes_a_button_or_a_detail_and_one_or_two_quoted_captions(string line) =>
        Assert.That(Validate(null, line).IsValid, Is.True, Validate(null, line).DescribeIssues());

    [TestCase("menu actions Copy", "quoted")]
    [TestCase("menu actions", "quoted")]
    [TestCase("menu actions \"a\" \"b\" \"c\"", "quoted")]
    [TestCase("menu Dear \"Copy\"", "opens no menu")]
    [TestCase("menu Nope \"Copy\"", "cannot run")]
    public void Menu_refuses_a_bad_shape_before_a_browser_opens(string line, string message) =>
        Assert.That(Validate(null, line).DescribeIssues(), Does.Contain(message));

    [TestCase("row-action Activities Title=UsrTest_Call \"Copy\"")]
    [TestCase("row-action Activities Title=UsrTest_Call;Start=x \"Delete\"")]
    public void Row_action_takes_a_detail_the_cells_and_the_caption_last(string line) =>
        Assert.That(Validate(null, line).IsValid, Is.True, Validate(null, line).DescribeIssues());

    [TestCase("row-action Activities Title=UsrTest_Call Copy", "quoted and last")]
    [TestCase("row-action Activities \"Copy\"", "quoted and last")]
    [TestCase("row-action actions Title=x \"Copy\"", "no row actions")]
    [TestCase("row-action Activities Nope=x \"Copy\"", "Nope")]
    public void Row_action_refuses_a_bad_shape(string line, string message) =>
        Assert.That(Validate(null, line).DescribeIssues(), Does.Contain(message));

    [Test]
    public void A_classic_detail_holds_a_menu_row_actions_and_takes_a_file()
    {
        Assert.That(typeof(IMenuHolder).IsAssignableFrom(typeof(Detail)), Is.True);
        Assert.That(typeof(IRowActionable).IsAssignableFrom(typeof(Detail)), Is.True);
        Assert.That(typeof(IUploadable).IsAssignableFrom(typeof(Detail)), Is.True);
    }

    [Test]
    public void Upload_into_a_detail_validates_and_an_empty_file_is_refused()
    {
        var folder = Directory.CreateTempSubdirectory("act-s63-").FullName;
        try
        {
            File.WriteAllText(Path.Combine(folder, "UsrTest_invoice.pdf"), "%PDF-1.4");
            File.WriteAllText(Path.Combine(folder, "empty.pdf"), string.Empty);
            Assert.That(Validate(folder, "upload Activities \"UsrTest_invoice.pdf\"").IsValid, Is.True);
            Assert.That(Validate(folder, "upload Activities \"empty.pdf\"").DescribeIssues(), Does.Contain("is empty"));
        }
        finally
        {
            Directory.Delete(folder, true);
        }
    }

    [TestCase("end", true)]
    [TestCase("end cancel-runs", true)]
    [TestCase("end \"cancel-runs\"", false)]
    [TestCase("end everything", false)]
    public void End_takes_nothing_or_cancel_runs(string line, bool valid) =>
        Assert.That(Validate(null, line).IsValid, Is.EqualTo(valid));

    [Test]
    public async Task End_cancel_runs_cancels_the_runs_still_running_since_the_case_began()
    {
        var plan = Validate(null, "end cancel-runs grace 0 second");
        var filters = new List<string>();
        var cancelled = false;
        var session = new FakeExecutionSession
        {
            OnQuery = (entity, _, filter, _) =>
            {
                filters.Add(filter);
                return entity == "SysProcessLog" && (!cancelled || !filter.StartsWith("(", StringComparison.Ordinal))
                    ? new[] { (IReadOnlyDictionary<string, string>)new Dictionary<string, string> { ["Id"] = "5d2a1c3e-0000-4000-8000-000000000001" } }
                    : Array.Empty<IReadOnlyDictionary<string, string>>();
            },
        };

        cancelled = true;
        await new EndCommand().ExecuteAsync(new CommandContext(plan.Steps[^1], Array.Empty<IUiElement>(), session, NullLogger.Instance));

        Assert.That(filters[0], Is.EqualTo("StartDate ge 2026-11-21T08:00:00.000Z and Status/Id eq " + EndCommand.RunningStatus));
        Assert.That(session.Cancelled, Is.EqualTo(new[] { "5d2a1c3e-0000-4000-8000-000000000001" }));
        Assert.That(session.DevNotes.Single(), Is.EqualTo("cancel-runs: cancelled 5d2a1c3e-0000-4000-8000-000000000001"));
    }

    [Test]
    public async Task End_cancel_runs_with_nothing_running_says_so_and_cancels_nothing()
    {
        var plan = Validate(null, "end cancel-runs grace 0 second");
        var session = new FakeExecutionSession();
        await new EndCommand().ExecuteAsync(new CommandContext(plan.Steps[^1], Array.Empty<IUiElement>(), session, NullLogger.Instance));
        Assert.That(session.Cancelled, Is.Empty);
        Assert.That(session.DevNotes.Single(), Does.Contain("no run"));
    }
}
