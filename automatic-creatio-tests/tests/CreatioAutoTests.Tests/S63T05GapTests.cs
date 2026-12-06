using CreatioAutoTests.Commands;
using CreatioAutoTests.Configuration;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Frontend.Classic.Composite;
using CreatioAutoTests.Tests.Support;
using CreatioAutoTests.Validation;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Playwright;

namespace CreatioAutoTests.Tests;

/// <summary>S63-T05: the six gaps the ten approval cases hit - date and path columns of 'check-record has', the row style, the upload retry, 'check-row ... within', the grace of 'end cancel-runs'.</summary>
[TestFixture]
public sealed class S63T05GapTests
{
    private static readonly PageDefinition Page = new()
    {
        Name = "UsrApprovalClassic", Url = "/0/Shell/#CardModuleV2/UsrApprovalPage", Type = "ClassicUI", Schema = "UsrApprovalPage", SourceFile = "x.json",
        Elements =
        {
            new ElementDefinition { Code = "Files", Type = "Detail", Label = "Files", Page = "UsrApprovalClassic", Extra = new() { ["name"] = Json("\"UsrApprovalFileDetail\""), ["columns"] = Json("[\"Name\",\"State\"]") } },
            new ElementDefinition { Code = "Title", Type = "Text", Label = "Title", Page = "UsrApprovalClassic" },
        },
    };

    private static System.Text.Json.JsonElement Json(string json) => System.Text.Json.JsonDocument.Parse(json).RootElement.Clone();

    private static ExecutionPlan Validate(params string[] lines)
    {
        var services = new ServiceCollection();
        services.AddSingleton<ValueCompatibilityPolicy>();
        return new ScriptValidator(CommandRegistry.Discover(), services.BuildServiceProvider()).Validate("p", "p.act",
            new ScriptParser().Parse(new[] { "use tester", "open UsrApprovalClassic" }.Concat(lines).ToArray()),
            new ValidationContext(CatalogBuilder.BuildPages(Page), new Dictionary<string, string>(), new[] { "tester" }, new Dictionary<string, ObjectDefinition>()));
    }

    private static CommandContext Context(ExecutionPlan plan, IExecutionSession session, params IUiElement[] targets) =>
        new(plan.Steps[^1], targets, session, NullLogger.Instance);

    private const string Row = "5d2a1c3e-0000-4000-8000-000000000001";

    // ---- 1 and 2: check-record has on a date and on a path ----

    private static FakeExecutionSession DateSession(string stamp, List<string>? selects = null) => new()
    {
        OnQuery = (_, select, _, _) =>
        {
            selects?.Add(select[0]);
            return select[0] == "UsrCheckedOnId"
                ? throw new InvalidOperationException("OData request failed with 400")
                : new IReadOnlyDictionary<string, string>[] { new Dictionary<string, string> { [select[0]] = stamp } };
        },
    };

    [TestCase("ne null", "2026-12-06T10:00:00.5Z", true)]
    [TestCase("ne null", "", false)]
    [TestCase("eq null", "", true)]
    [TestCase("eq null", "2026-12-06T10:00:00Z", false)]
    [TestCase("gt 2026-01-01T00:00:00Z", "2026-12-06T10:00:00.5Z", true)]
    [TestCase("lt 2026-01-01T00:00:00Z", "2026-12-06T10:00:00.5Z", false)]
    public async Task A_date_column_is_tested_for_set_and_compared_as_a_date(string check, string stamp, bool holds)
    {
        var plan = Validate("check-record UsrApprovalFile Id=" + Row + " has UsrCheckedOn " + check);
        var run = new CheckRecordCommand().ExecuteAsync(Context(plan, DateSession(stamp)));

        if (holds)
        {
            await run;
        }
        else
        {
            Assert.ThrowsAsync<CommandFailedException>(async () => await run);
        }
    }

    [Test]
    public async Task A_lookup_given_null_still_reads_its_id_column()
    {
        var selects = new List<string>();
        var session = new FakeExecutionSession
        {
            OnQuery = (_, select, _, _) =>
            {
                selects.Add(select[0]);
                return new IReadOnlyDictionary<string, string>[] { new Dictionary<string, string> { [select[0]] = Row } };
            },
        };

        await new CheckRecordCommand().ExecuteAsync(Context(Validate("check-record UsrApprovalFile Id=" + Row + " has UsrCheckedBy ne null"), session));

        Assert.That(selects, Is.EqualTo(new[] { "UsrCheckedById" }));
    }

    [TestCase("eq Supervisor", "UsrCheckedBy/Name eq 'Supervisor'")]
    [TestCase("startswith Super", "startswith(UsrCheckedBy/Name,'Super')")]
    [TestCase("ne Nobody", "UsrCheckedBy/Name ne 'Nobody'")]
    public async Task A_path_column_is_tested_in_the_filter(string check, string condition)
    {
        string? filter = null;
        var session = new FakeExecutionSession { OnRecordExists = (_, f) => { filter = f; return true; } };

        await new CheckRecordCommand().ExecuteAsync(Context(Validate("check-record UsrApprovalFile Id=" + Row + " has UsrCheckedBy/Name " + check), session));

        Assert.That(filter, Is.EqualTo("Id eq " + Row + " and " + condition));
    }

    [Test]
    public void A_path_that_does_not_match_fails_the_line()
    {
        var session = new FakeExecutionSession { OnRecordExists = (_, _) => false };
        var plan = Validate("check-record UsrApprovalFile Id=" + Row + " has UsrCheckedBy/Name eq Nobody");

        Assert.ThrowsAsync<CommandFailedException>(() => new CheckRecordCommand().ExecuteAsync(Context(plan, session)));
    }

    // ---- 3, 5: check-row has style, within ----

    private sealed class FakeDetail : IRowStyled
    {
        public int Reads { get; private set; }
        public int RowAppearsAtRead { get; init; } = 1;
        public string? Style { get; init; } = "line-through solid rgb(0, 0, 0) | none solid rgb(0, 0, 0)";
        public string Code => "Files";
        public string Label => "Files";
        public string? AskedProperty { get; private set; }

        public Task<bool> HasRowAsync(IReadOnlyList<RecordAssignment> cells, CancellationToken cancellationToken = default) =>
            Task.FromResult(++Reads >= RowAppearsAtRead);

        public Task<string?> RowStyleAsync(IReadOnlyList<RecordAssignment> cells, string property, CancellationToken cancellationToken = default)
        {
            AskedProperty = property;
            return Task.FromResult(++Reads >= RowAppearsAtRead ? Style : null);
        }

        public Task SelectRowAsync(IReadOnlyList<RecordAssignment> cells, CancellationToken cancellationToken = default) => Task.CompletedTask;
        public Task OpenRowAsync(IReadOnlyList<RecordAssignment> cells, CancellationToken cancellationToken = default) => Task.CompletedTask;
        public Task DeleteRowAsync(IReadOnlyList<RecordAssignment> cells, CancellationToken cancellationToken = default) => Task.CompletedTask;
    }

    private static readonly FakeExecutionSession Quick = new() { Settings = new RunSettings { PollIntervalMs = 5 } };

    [Test]
    public void The_style_form_and_the_budget_validate_and_the_classic_detail_can_tell_a_style()
    {
        Assert.That(typeof(IRowStyled).IsAssignableFrom(typeof(Detail)), Is.True);
        foreach (var line in new[]
        {
            "check-row Files Name=UsrTest_one.pdf;State=\"Rejected\" has style \"text-decoration: line-through\"",
            "check-row Files Name=UsrTest_one.pdf has style \"text-decoration: line-through\" within 10 second",
            "check-row Files Name=UsrTest_one.pdf exists within 5 second",
            "check-row Files Name=UsrTest_one.pdf not exists within 1 minute",
            "check-row Files count gt 0 within 5 second",
        })
        {
            var plan = Validate(line);
            Assert.That(plan.IsValid, Is.True, line + ": " + plan.DescribeIssues());
        }
    }

    [TestCase("check-row Files Name=a has style \"text-decoration\"", "exists")]
    [TestCase("check-row Files Name=a has style text-decoration", "exists")]
    [TestCase("check-row Files Name=a exists within soon second", "positive whole number")]
    [TestCase("check-row Files Name=a exists within 5 hour", "second' or 'minute")]
    [TestCase("check-row Files Nope=a has style \"color: red\"", "Nope")]
    [TestCase("check-row Title has style \"color: red\"", "no rows")]
    public void A_malformed_style_or_budget_is_refused_before_a_browser_opens(string line, string message) =>
        Assert.That(Validate(line).DescribeIssues(), Does.Contain(message));

    [Test]
    public async Task Has_style_reads_the_named_property_and_looks_for_the_value_in_it()
    {
        var detail = new FakeDetail();
        var plan = Validate("check-row Files Name=a;State=\"Rejected\" has style \"text-decoration: line-through\"");

        await new CheckRowCommand().ExecuteAsync(Context(plan, Quick, detail));

        Assert.That(detail.AskedProperty, Is.EqualTo("text-decoration"));
    }

    [Test]
    public void Has_style_fails_when_the_value_is_not_in_the_computed_style_or_the_row_is_missing()
    {
        var plan = Validate("check-row Files Name=a has style \"text-decoration: line-through\"");

        var plain = Assert.ThrowsAsync<CommandFailedException>(() => new CheckRowCommand().ExecuteAsync(Context(plan, Quick, new FakeDetail { Style = "none solid" })));
        Assert.That(plain!.Message, Does.Contain("does not contain"));
        var missing = Assert.ThrowsAsync<CommandFailedException>(() => new CheckRowCommand().ExecuteAsync(Context(plan, Quick, new FakeDetail { RowAppearsAtRead = 99 })));
        Assert.That(missing!.Message, Does.Contain("no row"));
    }

    [Test]
    public async Task Check_row_within_reads_the_grid_again_until_the_row_is_there()
    {
        var detail = new FakeDetail { RowAppearsAtRead = 3 };
        var plan = Validate("check-row Files Name=a exists within 30 second");

        await new CheckRowCommand().ExecuteAsync(Context(plan, Quick, detail));

        Assert.That(detail.Reads, Is.EqualTo(3));
    }

    [Test]
    public void Check_row_without_within_reads_once()
    {
        var detail = new FakeDetail { RowAppearsAtRead = 3 };
        var plan = Validate("check-row Files Name=a exists");

        Assert.ThrowsAsync<CommandFailedException>(() => new CheckRowCommand().ExecuteAsync(Context(plan, Quick, detail)));
        Assert.That(detail.Reads, Is.EqualTo(1));
    }

    [Test]
    public void An_unquoted_value_with_a_space_reads_as_one_cell_value()
    {
        var plan = Validate("check-row Files Name=a;State=Old version exists");
        var cells = new[] { "Name=a", "State=Old version" };

        Assert.That(plan.IsValid, Is.True, plan.DescribeIssues());
        Assert.That(RecordAssignments.TryParse(RecordAssignments.Rejoin(plan.Steps[^1].Command.Arguments.Skip(1).Take(plan.Steps[^1].Command.ArgumentCount - 2)), out var parsed, out _), Is.True);
        Assert.That(parsed.Select(c => c.Column + "=" + c.Value), Is.EqualTo(cells));
    }

    // ---- 4: the second upload ----

    private sealed class FakeChooser : IFileChooser
    {
        public List<string> Files { get; } = new();
        public IPage Page => null!;
        public IElementHandle Element => null!;
        public bool IsMultiple => false;
        public Task SetFilesAsync(string files, FileChooserSetFilesOptions? options = null) { Files.Add(files); return Task.CompletedTask; }
        public Task SetFilesAsync(IEnumerable<string> files, FileChooserSetFilesOptions? options = null) => Task.CompletedTask;
        public Task SetFilesAsync(FilePayload files, FileChooserSetFilesOptions? options = null) => Task.CompletedTask;
        public Task SetFilesAsync(IEnumerable<FilePayload> files, FileChooserSetFilesOptions? options = null) => Task.CompletedTask;
    }

    [Test]
    public async Task An_upload_whose_first_click_opens_no_chooser_clicks_again_after_the_detail_settles()
    {
        var chooser = new FakeChooser();
        int clicks = 0, settles = 0;

        await Detail.UploadWithRetryAsync("Files", "a.pdf",
            () => ++clicks < 2 ? throw new TimeoutException() : Task.FromResult<IFileChooser>(chooser),
            () => { settles++; return Task.CompletedTask; });

        Assert.That((clicks, settles, chooser.Files), Is.EqualTo((2, 1, new List<string> { "a.pdf" })));
    }

    [Test]
    public void An_upload_that_never_opens_a_chooser_fails_after_the_last_attempt()
    {
        var clicks = 0;

        var failure = Assert.ThrowsAsync<CommandFailedException>(() => Detail.UploadWithRetryAsync("Files", "a.pdf",
            () => { clicks++; throw new TimeoutException(); }, () => Task.CompletedTask));

        Assert.That(clicks, Is.EqualTo(3));
        Assert.That(failure!.Message, Does.Contain("no file chooser opened by Files"));
    }

    // ---- 6: the grace of end cancel-runs ----

    [TestCase("end cancel-runs", 3000)]
    [TestCase("end cancel-runs grace 7 second", 7000)]
    [TestCase("end cancel-runs grace 0 second", 0)]
    public void End_cancel_runs_waits_a_grace_that_is_3_seconds_unless_the_line_says_another(string line, int graceMs)
    {
        var plan = Validate(line);

        Assert.That(plan.IsValid, Is.True, plan.DescribeIssues());
        Assert.That(EndCommand.GraceMs(plan.Steps[^1].Command), Is.EqualTo(graceMs));
    }

    [TestCase("end cancel-runs grace 61 second")]
    [TestCase("end cancel-runs grace -1 second")]
    [TestCase("end cancel-runs grace 3")]
    [TestCase("end cancel-runs wait 3 second")]
    [TestCase("end grace 3 second")]
    public void A_malformed_grace_is_refused(string line) => Assert.That(Validate(line).IsValid, Is.False);

    [Test]
    public async Task End_cancel_runs_lists_the_runs_only_after_the_grace()
    {
        var plan = Validate("end cancel-runs grace 1 second");
        var firstQueryAt = DateTime.MinValue;
        var session = new FakeExecutionSession { OnQuery = (_, _, _, _) => { firstQueryAt = firstQueryAt == DateTime.MinValue ? DateTime.UtcNow : firstQueryAt; return Array.Empty<IReadOnlyDictionary<string, string>>(); } };
        var started = DateTime.UtcNow;

        await new EndCommand().ExecuteAsync(Context(plan, session));

        Assert.That((firstQueryAt - started).TotalMilliseconds, Is.GreaterThanOrEqualTo(900));
    }
}
