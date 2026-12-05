using System.Diagnostics;
using CreatioAutoTests.Commands;

namespace CreatioAutoTests.Tests;

[TestFixture]
public sealed class CheckStatePollTests
{
    [Test]
    public async Task A_state_that_flips_within_the_budget_passes()
    {
        var clock = Stopwatch.StartNew();

        var actual = await CheckCommand.PollStateAsync(
            () => Task.FromResult(clock.ElapsedMilliseconds > 1000), expected: true, timeoutMs: 5000, CancellationToken.None);

        Assert.That(actual, Is.True);
    }

    [Test]
    public async Task A_state_that_never_flips_returns_the_last_value_after_the_budget()
    {
        var clock = Stopwatch.StartNew();

        var actual = await CheckCommand.PollStateAsync(
            () => Task.FromResult(false), expected: true, timeoutMs: 600, CancellationToken.None);

        Assert.Multiple(() =>
        {
            Assert.That(actual, Is.False);
            Assert.That(clock.ElapsedMilliseconds, Is.GreaterThanOrEqualTo(550));
        });
    }
}
