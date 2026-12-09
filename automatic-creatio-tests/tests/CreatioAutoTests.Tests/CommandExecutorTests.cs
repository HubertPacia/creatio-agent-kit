using System.Net;
using CreatioAutoTests.Commands;
using CreatioAutoTests.Configuration;
using CreatioAutoTests.Session;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Runner;
using CreatioAutoTests.Tests.Support;
using CreatioAutoTests.Validation;
using CreatioAutoTests.Validation.Validators;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging.Abstractions;

namespace CreatioAutoTests.Tests;

[TestFixture]
public sealed class CommandExecutorTests
{
    [SetUp]
    public void SetUp()
    {
        SucceedingTestCommand.Calls = 0;
        FailedTestCommand.Calls = 0;
    }

    [Test]
    public async Task Failures_stop_or_continue_as_configured_and_are_recorded()
    {
        var stop = await Execute(false, typeof(FailedTestCommand), typeof(SucceedingTestCommand));
        Assert.That(stop.Outcomes, Has.Count.EqualTo(1));
        Assert.That(SucceedingTestCommand.Calls, Is.EqualTo(0));
        Assert.That(stop.Success, Is.False);
        Assert.That(stop.FailureSummary, Does.Contain("expected command failure"));

        SucceedingTestCommand.Calls = 0;
        var keepGoing = await Execute(true, typeof(FailedTestCommand), typeof(SucceedingTestCommand));
        Assert.That(keepGoing.Outcomes, Has.Count.EqualTo(2));
        Assert.That(keepGoing.Outcomes.Count(outcome => !outcome.Success), Is.EqualTo(1));
        Assert.That(SucceedingTestCommand.Calls, Is.EqualTo(1));
    }

    [Test]
    public async Task Generic_failures_and_invalid_plans_have_the_expected_results()
    {
        var generic = await Execute(false, typeof(BrokenTestCommand));
        Assert.That(generic.Outcomes[0].Message, Does.Contain("InvalidOperationException"));

        var executor = CreateExecutor();
        var invalid = ExecutionPlan.Invalid("case", "case.act", new[] { new ValidationIssue(1, "bad", "bad input") });
        var result = await executor.ExecuteAsync(invalid, new FakeExecutionSession());
        Assert.That(result.Outcomes, Is.Empty);
        Assert.That(result.Success, Is.False);
        Assert.That(result.FailureSummary, Is.EqualTo("1 validation error(s)"));

        var passed = new TestCaseResult { Name = "case", FilePath = "case.act" };
        Assert.That(passed.Success, Is.True);
        Assert.That(passed.FailureSummary, Is.Null);
        var runError = new TestCaseResult { Name = "broken", FilePath = "broken.act", RunError = "runner broke" };
        Assert.That(runError.Success, Is.False);
        Assert.That(runError.FailureSummary, Is.EqualTo("runner broke"));
        var analysisFailure = new TestCaseResult { Name = "analysis", FilePath = "analysis.act", RunError = "failed" };
        Assert.That(new RunResult { Cases = new[] { passed }, AnalysisScripts = new[] { analysisFailure } }.Success, Is.False);
    }

    [TestCase(1, false)]
    [TestCase(10000, true)]
    public async Task A_performance_budget_checks_elapsed_call_time_and_reports_it(int budget, bool success)
    {
        var step = Step(typeof(DelayedTestCommand), 1);
        step = step with { Command = step.Command with { BudgetMilliseconds = budget } };
        var plan = ExecutionPlan.Valid("case", "case.act", new[] { step });

        var result = await CreateExecutor().ExecuteAsync(plan, new FakeExecutionSession());
        Assert.That(result.Success, Is.EqualTo(success));
        Assert.That(result.Outcomes.Single().ReportedDuration!.Value.TotalMilliseconds, Is.GreaterThan(1));
        if (!success)
        {
            Assert.That(result.FailureSummary, Does.Contain("performance budget of 1 ms"));
        }

        var text = TextReportWriter.Render(new RunResult { Cases = new[] { result } });
        Assert.That(text, Does.Match(@"line 1: test \(took [\d.]+ ms\)"));
    }

    [TestCase(1, false)]
    [TestCase(3, true)]
    public async Task An_over_budget_compares_the_percentile_and_reports_the_distribution(int outliers, bool fails)
    {
        OutlierTestCommand.Calls = 0;
        OutlierTestCommand.SlowFrom = 23 - outliers; // the last <outliers> of 20 measured runs after 2 warm-ups are slow
        var step = Step(typeof(OutlierTestCommand), 1);
        step = step with { Command = step.Command with { BudgetMilliseconds = 40, Observations = 20, Warmups = 2, Percentile = 95 } };
        var plan = ExecutionPlan.Valid("case", "case.act", new[] { step });

        var result = await CreateExecutor().ExecuteAsync(plan, new FakeExecutionSession());
        Assert.That(OutlierTestCommand.Calls, Is.EqualTo(22));
        Assert.That(result.Success, Is.EqualTo(!fails));
        var text = TextReportWriter.Render(new RunResult { Cases = new[] { result } });
        Assert.That(text, Does.Contain("over 20 warm 2 concurrency 1 p95: min").And.Contain("errors 0, budget 40 ms"));
    }

    [Test]
    public async Task A_single_budget_is_labelled_single_and_a_failed_run_fails_an_over_line()
    {
        var single = Step(typeof(SucceedingTestCommand), 1);
        single = single with { Command = single.Command with { BudgetMilliseconds = 10000 } };
        var ok = await CreateExecutor().ExecuteAsync(ExecutionPlan.Valid("case", "case.act", new[] { single }), new FakeExecutionSession());
        Assert.That(ok.Outcomes.Single().Message, Is.EqualTo("single observation"));

        var over = Step(typeof(FailedTestCommand), 1);
        over = over with { Command = over.Command with { BudgetMilliseconds = 10000, Observations = 3 } };
        var failed = await CreateExecutor().ExecuteAsync(ExecutionPlan.Valid("case", "case.act", new[] { over }), new FakeExecutionSession());
        Assert.That(failed.Success, Is.False);
        Assert.That(failed.FailureSummary, Does.Contain("3 run(s) failed").And.Contain("expected command failure"));
    }

    [TestCase(false)]
    [TestCase(true)]
    public async Task Timings_include_unbudgeted_successes_and_failures_when_enabled(bool timings)
    {
        var plan = ExecutionPlan.Valid("case", "case.act",
            new[] { Step(typeof(SucceedingTestCommand), 1), Step(typeof(FailedTestCommand), 2),
                Step(typeof(BrokenTestCommand), 3) });
        var result = await CreateExecutor().ExecuteAsync(plan, new FakeExecutionSession
        {
            Settings = new Configuration.RunSettings { Timings = timings, ContinueOnFailure = true }
        });

        Assert.That(result.Outcomes.Count(outcome => outcome.ReportedDuration.HasValue),
            Is.EqualTo(timings ? 3 : 0));
        Assert.That(TextReportWriter.Render(new RunResult { Cases = new[] { result } }).Contains("(took ",
            StringComparison.Ordinal), Is.EqualTo(timings));
    }

    [TestCase(false)]
    [TestCase(true)]
    public async Task Http_timeout_is_reported_and_preserves_write_case_stop(bool stopOnFailure)
    {
        var settings = new RunSettings { HttpTimeoutSeconds = 1, ContinueOnFailure = true };
        using var client = new CreatioODataClient(
            new EnvironmentConfig
            {
                BaseUrl = "https://dev.example.com",
                Users = { new UserCredentials { Username = "Supervisor", Password = "Supervisor" } },
            },
            new SiteConfig(), NullLogger<CreatioODataClient>.Instance, new SlowODataHandler(), settings);
        using var services = new ServiceCollection().AddSingleton(client).BuildServiceProvider();
        var executor = new CommandExecutor(services, NullLoggerFactory.Instance);
        var plan = ExecutionPlan.Valid("UsrOrder", "UsrOrder.act",
            new[] { Step(typeof(SlowODataCommand), 1), Step(typeof(SucceedingTestCommand), 2) });
        plan.StopOnFailure = stopOnFailure;

        var result = await executor.ExecuteAsync(plan, new FakeExecutionSession { Settings = settings });

        Assert.That(result.Outcomes[0].Message, Is.EqualTo("timeout after 1 s"));
        Assert.That(result.Outcomes, Has.Count.EqualTo(stopOnFailure ? 1 : 2));
        Assert.That(SucceedingTestCommand.Calls, Is.EqualTo(stopOnFailure ? 0 : 1));
        Assert.That(result.Success, Is.False);
        Assert.That(TextReportWriter.Render(new RunResult { Cases = new[] { result } }),
            Does.Contain("timeout after 1 s"));
    }

    public sealed class SlowODataCommand(CreatioODataClient client) : ICommand
    {
        public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default) =>
            await client.ForUser("Supervisor").QueryAsync("UsrOrder", cancellationToken: cancellationToken);
    }

    private sealed class SlowODataHandler : HttpMessageHandler
    {
        protected override async Task<HttpResponseMessage> SendAsync(
            HttpRequestMessage request, CancellationToken cancellationToken)
        {
            if (request.Method == HttpMethod.Get)
            {
                await Task.Delay(Timeout.InfiniteTimeSpan, cancellationToken);
            }

            return new HttpResponseMessage(HttpStatusCode.OK) { Content = new StringContent("{\"Code\":0}") };
        }
    }

    public sealed class DelayedTestCommand : ICommand
    {
        public Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default) =>
            Task.Delay(40, cancellationToken);
    }

    /// <summary>Fast, except from call number <c>SlowFrom</c> on: the slow runs are the outliers.</summary>
    public sealed class OutlierTestCommand : ICommand
    {
        public static int Calls;
        public static int SlowFrom;

        public Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default) =>
            Task.Delay(Interlocked.Increment(ref Calls) >= SlowFrom ? 120 : 1, cancellationToken);
    }

    private static async Task<TestCaseResult> Execute(bool continueOnFailure, params Type[] commandTypes)
    {
        var plan = ExecutionPlan.Valid("case", "case.act", commandTypes.Select((type, index) => Step(type, index + 1)).ToArray());
        return await CreateExecutor().ExecuteAsync(plan, new FakeExecutionSession
        {
            Settings = new Configuration.RunSettings { ContinueOnFailure = continueOnFailure }
        });
    }

    private static CommandExecutor CreateExecutor() =>
        new(new ServiceCollection().BuildServiceProvider(), NullLoggerFactory.Instance);

    private static ExecutionStep Step(Type type, int line) => new(
        new ParsedCommand(line, "test", "test", Array.Empty<CommandToken>()),
        new CommandRegistration("test" + line, type, typeof(NoArgumentsValidator), Array.Empty<Type>(), null),
        Array.Empty<ResolvedTarget>());
}