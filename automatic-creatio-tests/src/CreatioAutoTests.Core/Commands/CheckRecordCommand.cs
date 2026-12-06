using System.Globalization;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Validation.Validators;
using Microsoft.Extensions.Logging;

namespace CreatioAutoTests.Commands;

/// <summary>
/// Asserts that a record matching a filter exists, or does not, by reading the object over OData.
/// This is how a process case proves a side effect: the record the process was meant to create,
/// change or delete.
/// </summary>
[Command("check-record",
    Validator = typeof(RecordCheckValidator),
    Usage = "check-record <object> Column=Value;Column=Value [not] exists | check-record <object> <filter> has <column> <op> <value>")]
public sealed class CheckRecordCommand : ICommand
{
    /// <summary>Queries the object with the filter and compares the outcome with the expectation.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var entity = context.Command.ValueAt(0)!;
        if (RecordCheckValidator.HasForm(context.Command, out var hasFilter, out var column, out var op, out var valueToken))
        {
            await CheckValueAsync(context, entity, BuildFilter(context.Assignments(hasFilter), context.Session.StaticValues),
                column, op, valueToken, cancellationToken).ConfigureAwait(false);
            return;
        }

        var expected = RecordCheckValidator.Expectation(context.Command, out var filterTokens)!.Value;
        var filter = BuildFilter(context.Assignments(filterTokens), context.Session.StaticValues);

        var found = await context.Session.RecordExistsAsync(entity, filter, cancellationToken).ConfigureAwait(false);
        context.Logger.LogDebug("{Entity} where {Filter}: {Found}.", entity, filter, found ? "found" : "none");

        if (found != expected)
        {
            throw new CommandFailedException(
                "'" + entity + "' where " + filter + (expected ? " has no record." : " has a record but none was expected."));
        }
    }

    /// <summary>
    /// 'has': reads the column of the matching record and compares it. A number compares as a number and a date
    /// as a date (an OData stamp <c>2026-12-06T10:00:00.5Z</c> against <c>2026-01-01T00:00:00Z</c>), judged by the expected value; a GUID reads the lookup's <c>Id</c> column;
    /// <c>null</c> is the empty value of a date or a lookup (<c>ne null</c> is "set"); a path column (<c>UsrBy/Name</c>) is tested in the filter.
    /// </summary>
    private static async Task CheckValueAsync(CommandContext context, string entity, string filter, string column, string op,
        CommandToken valueToken, CancellationToken cancellationToken)
    {
        var expected = valueToken.IsQuoted ? valueToken.Value : context.Substitute(valueToken.Value);
        expected = !valueToken.IsQuoted && context.Session.StaticValues.TryGetValue(expected, out var staticValue) ? staticValue : expected;

        if (column.Contains('/'))
        {
            // A path (UsrBy/Name) is not a $select column: the filter takes it, so the record either has the value or it does not.
            var pathFilter = filter + " and " + ODataValues.PathCondition(column, op, expected, valueToken.IsQuoted);
            if (!await context.Session.RecordExistsAsync(entity, pathFilter, cancellationToken).ConfigureAwait(false))
            {
                throw new CommandFailedException("'" + entity + "' where " + filter + " has no " + column + " " + op + " \"" + expected + "\".");
            }

            return;
        }

        var select = ODataValues.ColumnFor(column, expected, valueToken.IsQuoted);
        IReadOnlyList<IReadOnlyDictionary<string, string>> rows;
        try
        {
            rows = await context.Session.QueryRecordsAsync(entity, new[] { select }, filter, 1, cancellationToken).ConfigureAwait(false);
        }
        catch (InvalidOperationException) when (select != column && !valueToken.IsQuoted && expected == "null")
        {
            // 'null' does not say whether the column is a lookup (UsrById) or a plain one (a date): the plain name is the second try.
            select = column;
            rows = await context.Session.QueryRecordsAsync(entity, new[] { select }, filter, 1, cancellationToken).ConfigureAwait(false);
        }

        if (rows.Count == 0)
        {
            throw new CommandFailedException("'" + entity + "' where " + filter + ": no such record.");
        }

        var actual = ODataValues.DateOrSame(rows[0][select]);
        expected = !valueToken.IsQuoted && expected == "null" ? string.Empty : ODataValues.DateOrSame(expected);
        var kind = decimal.TryParse(actual, NumberStyles.Number, CultureInfo.InvariantCulture, out _) &&
                   decimal.TryParse(expected, NumberStyles.Number, CultureInfo.InvariantCulture, out _)
            ? Frontend.ValueKind.Number
            : Frontend.IsoDateTime.Parse(actual) is not null && Frontend.IsoDateTime.Parse(expected) is not null
                ? Frontend.ValueKind.DateTime
                : Frontend.ValueKind.Text;

        if (!ValueComparer.Satisfies(kind, actual, expected, op))
        {
            throw new CommandFailedException("'" + entity + "' where " + filter + " has " + select + " = \"" + actual + "\", which is not " + op + " \"" + expected + "\".");
        }
    }

    /// <summary>
    /// Builds the OData filter. The literal's form decides its type: a GUID, <c>true</c>/<c>false</c>
    /// and a number go unquoted, everything else is a string. A lookup column given a GUID is addressed
    /// by the path <c>Column/Id</c> (<see cref="ODataValues.FilterColumn"/>).
    /// </summary>
    public static string BuildFilter(IReadOnlyList<RecordAssignment> assignments, IReadOnlyDictionary<string, string> staticValues)
    {
        return string.Join(" and ", assignments.Select(assignment =>
        {
            var value = !assignment.Quoted && staticValues.TryGetValue(assignment.Value, out var staticValue) ? staticValue : assignment.Value;
            return ODataValues.FilterColumn(assignment.Column, value, assignment.Quoted) + " eq " + ODataValues.FilterLiteral(value, assignment.Quoted);
        }));
    }
}
