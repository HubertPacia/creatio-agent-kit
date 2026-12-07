using CreatioAutoTests.Execution;

namespace CreatioAutoTests.Tests;

[TestFixture]
public class ScriptParserTests
{
    private readonly ScriptParser _parser = new();

    [TestCase("start UsrOrder_Process WITHIN 500MS", 500)]
    [TestCase("insert UsrOrder as Order set UsrName=Sample within 0ms", 0)]
    [TestCase("update UsrOrder $Order set UsrAmount=5 within 100ms", 100)]
    [TestCase("open UsrOrderPage within 2147483648ms", -1)]
    [TestCase("click SaveButton within -5ms", -1)]
    public void A_millisecond_clause_is_parsed_separately_from_command_arguments(string line, int milliseconds)
    {
        var command = _parser.Parse(new[] { line }).Single();

        Assert.That(command.BudgetMilliseconds, Is.EqualTo(milliseconds));
        Assert.That(command.RawText, Is.EqualTo(line));
        Assert.That(command.Arguments.Select(a => a.Value), Does.Not.Contain("within").IgnoreCase);
    }

    [TestCase("start UsrOrder_Process within 500ms over 20 warm 2 p90", 500, 20, 2, 90)]
    [TestCase("open UsrOrderPage WITHIN 500 OVER 20", 500, 20, 0, 95)]
    [TestCase("click SaveButton within 500 over 0", -1, 0, 0, 95)]
    [TestCase("click SaveButton within 500 over 5 p101", -1, 5, 0, 101)]
    [TestCase("click SaveButton within 500 over 5 warm", -1, 5, 0, 95)]
    public void An_over_clause_sets_observations_warmups_and_percentile(string line, int budget, int n, int warm, int q)
    {
        var command = _parser.Parse(new[] { line }).Single();

        Assert.That(command.BudgetMilliseconds, Is.EqualTo(budget));
        Assert.That(command.Observations, Is.EqualTo(n));
        Assert.That((command.Warmups, command.Percentile), Is.EqualTo((warm, q)));
        Assert.That(command.Arguments.Select(a => a.Value), Does.Not.Contain("within").IgnoreCase.And.Not.Contain("over").IgnoreCase);
    }

    [TestCase("update UsrOrder $Order set UsrName=\"Sample within 500ms\"")]
    [TestCase("open UsrOrderPage for within")]
    [TestCase("wait-count UsrOrder UsrName=Sample eq 1 within 5 second")]
    public void Other_uses_of_within_are_kept(string line)
    {
        var command = _parser.Parse(new[] { line }).Single();

        Assert.That(command.BudgetMilliseconds, Is.Null);
        Assert.That(command.Arguments, Is.EqualTo(ScriptParser.Tokenize(line).Skip(1)));
    }

    [Test]
    public void Blank_lines_and_comments_are_skipped_but_line_numbers_are_kept()
    {
        var commands = _parser.Parse(new[]
        {
            "# a comment",
            string.Empty,
            "use tester",
            "   ",
            "open TestPage"
        });

        Assert.That(commands.Select(c => c.LineNumber), Is.EqualTo(new[] { 3, 5 }));
        Assert.That(commands[0].Keyword, Is.EqualTo("use"));
        Assert.That(commands[1].Keyword, Is.EqualTo("open"));
    }

    [Test]
    public void A_quoted_argument_keeps_its_spaces_and_is_marked_as_quoted()
    {
        var command = _parser.Parse(new[] { "set Name \"Sample Name 123\"" }).Single();

        Assert.That(command.ArgumentCount, Is.EqualTo(2));
        Assert.That(command.ValueAt(1), Is.EqualTo("Sample Name 123"));
        Assert.That(command.Arguments[1].IsQuoted, Is.True);
    }

    [Test]
    public void An_unquoted_argument_is_not_marked_as_quoted()
    {
        var command = _parser.Parse(new[] { "set Notes Name" }).Single();

        Assert.That(command.Arguments[1].IsQuoted, Is.False);
        Assert.That(command.ValueAt(1), Is.EqualTo("Name"));
    }

    [Test]
    public void An_empty_quoted_argument_survives_tokenizing()
    {
        var command = _parser.Parse(new[] { "check-value Account eq \"\"" }).Single();

        Assert.That(command.ArgumentCount, Is.EqualTo(3));
        Assert.That(command.ValueAt(2), Is.EqualTo(string.Empty));
        Assert.That(command.Arguments[2].IsQuoted, Is.True);
    }
}
