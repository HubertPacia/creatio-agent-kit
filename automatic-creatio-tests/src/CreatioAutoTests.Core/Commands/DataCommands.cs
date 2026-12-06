using System.Globalization;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Validation.Validators;

namespace CreatioAutoTests.Commands;

/// <summary>
/// Inserts a record over OData, as a user would through a page: the object's listeners and the database's
/// triggers react the same way. The Id becomes <c>$alias</c>; the record is deleted when the case ends,
/// passed or not, unless the line says <c>keep</c>.
///   insert UsrOrder as Order set UsrName=Listener bed;UsrAmount=500
/// With <c>expect error "text"</c> the write must be refused, with the text in the error; no alias is bound.
/// </summary>
[Command("insert", Validator = typeof(InsertValidator), Usage = "insert <object> as <alias> [keep] set Column=Value;...[;file=<path under TestData>] [expect error \"<text>\"]")]
public sealed class InsertCommand : ICommand
{
    /// <summary>Inserts the record and binds its Id to the alias.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var keep = DataShapes.Is(context.Command, 3, "keep");
        var expect = DataShapes.ExpectError(context.Command);
        var skip = keep ? 5 : 4;
        var values = context.Assignments(context.Command.Arguments.Skip(skip).Take(expect.Count - skip));
        var file = values.FirstOrDefault(v => v.Column == InsertCommandFile.Key);
        if (file.Column is not null)
        {
            values = WithFileDefaults(values.Where(v => v.Column != InsertCommandFile.Key).ToList(), file.Value);
        }

        var entity = context.Command.ValueAt(0)!;
        var write = async () =>
        {
            var id = await context.Session.InsertRecordAsync(entity, Resolve(context, values), keep, cancellationToken).ConfigureAwait(false);
            if (file.Column is not null)
            {
                // the content goes the way the platform stores it: Data, Size and the storage are set by the PUT of Data (8.3.2, S62-T06 row 10)
                var path = UploadValidator.Resolve(context.Session.Settings.TestDataDirectory, file.Value, out _)!;
                await context.Session.PutRecordDataAsync(entity, id, await File.ReadAllBytesAsync(path, cancellationToken).ConfigureAwait(false), cancellationToken)
                    .ConfigureAwait(false);
            }

            return id;
        };
        if (expect.Expected)
        {
            await ExpectRefusal(write, expect.Text).ConfigureAwait(false);
            return;
        }

        context.Session.Variables[CaseVariables.NameOf(context.Command.ValueAt(2)!)] = await write().ConfigureAwait(false);
    }

    /// <summary>
    /// Runs a write that must be refused. Passes when it fails with an error holding <paramref name="text"/> (case-blind;
    /// any error when null); a saved record fails the step naming its id (the session's cleanup deletes it).
    /// <paramref name="outcome"/> names what the write did when it was not refused ("saved", "deleted").
    /// </summary>
    internal static async Task ExpectRefusal(Func<Task<string>> write, string? text, string outcome = "saved")
    {
        string saved;
        try
        {
            saved = await write().ConfigureAwait(false);
        }
        catch (InvalidOperationException ex)
        {
            var said = DataShapes.ErrorText(ex.Message);
            if (text is not null && !said.Contains(text, StringComparison.OrdinalIgnoreCase))
            {
                throw new CommandFailedException("expected an error containing \"" + text + "\" but the write failed with: " + said);
            }

            return;
        }

        throw new CommandFailedException("expected an error" + (text is null ? string.Empty : " containing \"" + text + "\"") + " but the record was " + outcome + ": " + saved);
    }

    /// <summary>A file record without <c>Type</c> is of the type File, and without <c>Name</c> it is named after the file.</summary>
    private static IReadOnlyList<RecordAssignment> WithFileDefaults(List<RecordAssignment> values, string path)
    {
        if (!values.Any(v => v.Column is "Type" or "TypeId"))
        {
            values.Add(new RecordAssignment("TypeId", InsertCommandFile.FileTypeId));
        }

        if (!values.Any(v => v.Column == "Name"))
        {
            values.Add(new RecordAssignment("Name", Path.GetFileName(path), Quoted: true));
        }

        return values;
    }

    /// <summary>A value naming a static value is written as that value, as in the filters.</summary>
    internal static IReadOnlyList<RecordAssignment> Resolve(CommandContext context, IReadOnlyList<RecordAssignment> values) =>
        values.Select(v => !v.Quoted && context.Session.StaticValues.TryGetValue(v.Value, out var s) ? v with { Value = s } : v).ToArray();
}

/// <summary>Changes columns of a record over OData: <c>update UsrOrder $Order set UsrAmount=5000</c>; <c>expect error "text"</c> makes a refusal the pass.</summary>
[Command("update", Validator = typeof(UpdateValidator), Usage = "update <object> $alias|<guid> set Column=Value;... [expect error \"<text>\"]")]
public sealed class UpdateCommand : ICommand
{
    /// <summary>Patches the record.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var expect = DataShapes.ExpectError(context.Command);
        var id = context.Substitute(context.Command.ValueAt(1)!);
        var values = InsertCommand.Resolve(context, context.Assignments(context.Command.Arguments.Skip(3).Take(expect.Count - 3)));
        var write = async () =>
        {
            await context.Session.UpdateRecordAsync(context.Command.ValueAt(0)!, id, values, cancellationToken).ConfigureAwait(false);
            return id;
        };
        if (expect.Expected)
        {
            await InsertCommand.ExpectRefusal(write, expect.Text).ConfigureAwait(false);
            return;
        }

        await write().ConfigureAwait(false);
    }
}

/// <summary>
/// Deletes a record over OData: <c>delete UsrOrder $Order</c>. The alias leaves the cleanup list.
/// With <c>expect error "text"</c> the delete must be refused (a record a foreign key still references); the alias stays on the cleanup list.
/// </summary>
[Command("delete", Validator = typeof(DeleteValidator), Usage = "delete <object> $alias|<guid> [expect error \"<text>\"]")]
public sealed class DeleteCommand : ICommand
{
    /// <summary>Deletes the record.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var entity = context.Command.ValueAt(0)!;
        var id = context.Substitute(context.Command.ValueAt(1)!);
        var expect = DataShapes.ExpectError(context.Command);
        if (!expect.Expected)
        {
            await context.Session.DeleteRecordAsync(entity, id, cancellationToken).ConfigureAwait(false);
            return;
        }

        await InsertCommand.ExpectRefusal(async () =>
        {
            await context.Session.DeleteRecordAsync(entity, id, cancellationToken).ConfigureAwait(false);
            return id;
        }, expect.Text, "deleted").ConfigureAwait(false);
    }
}

/// <summary>
/// Deletes every record matching a filter, as the case's user - the records a page created, which the case
/// has no alias for. Refuses a filter matching more than <see cref="DataShapes.DeleteLimit"/> records and one
/// matching none.
///   delete-record UsrOrder UsrName=Bed 1
///   delete-record UsrOrder UsrName starts with UsrTest_
/// With <c>expect error "text"</c> every matching delete must be refused.
/// </summary>
[Command("delete-record", Validator = typeof(DeleteRecordValidator), Usage = "delete-record <object> Column=Value;...|<Column> starts with <prefix> [expect error \"<text>\"]")]
public sealed class DeleteRecordCommand : ICommand
{
    /// <summary>Reads the matching Ids and deletes each.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var entity = context.Command.ValueAt(0)!;
        var expect = DataShapes.ExpectError(context.Command);
        var filter = DataShapes.IsStartsWith(context.Command, expect.Count)
            ? "startswith(" + context.Command.ValueAt(1) + ",'" +
              (context.Command.ArgumentAt(4)!.IsQuoted ? context.Command.ValueAt(4) : context.Substitute(context.Command.ValueAt(4)!))!.Replace("'", "''") + "')"
            : CheckRecordCommand.BuildFilter(context.Assignments(context.Command.Arguments.Skip(1).Take(expect.Count - 1)), context.Session.StaticValues);
        var rows = await context.Session.QueryRecordsAsync(entity, new[] { "Id" }, filter, DataShapes.DeleteLimit + 1, cancellationToken)
            .ConfigureAwait(false);

        if (rows.Count == 0)
        {
            throw new CommandFailedException("'" + entity + "' where " + filter + ": no record to delete.");
        }

        if (rows.Count > DataShapes.DeleteLimit)
        {
            var count = await context.Session.CountRecordsAsync(entity, filter, cancellationToken).ConfigureAwait(false);
            throw new CommandFailedException("'" + entity + "' where " + filter + " matches " + count + " records; 'delete-record' deletes at most " +
                                             DataShapes.DeleteLimit + ". Narrow the filter.");
        }

        foreach (var row in rows)
        {
            var id = row["Id"];
            var delete = async () =>
            {
                await context.Session.DeleteRecordAsync(entity, id, cancellationToken).ConfigureAwait(false);
                return id;
            };
            if (expect.Expected)
            {
                await InsertCommand.ExpectRefusal(delete, expect.Text, "deleted").ConfigureAwait(false);
            }
            else
            {
                await delete().ConfigureAwait(false);
            }
        }
    }
}

/// <summary>
/// Keeps the value an element holds, as text, in a case variable: <c>remember UsrNumber as $first</c>.
/// </summary>
[Command("remember", Validator = typeof(RememberValidator), SupportedTargets = new[] { typeof(IValueElement) },
    Usage = "remember <code> as $name")]
public sealed class RememberCommand : ICommand
{
    /// <summary>Reads the element's value into the variable.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        if (DialogShapes.IsDialog(context.Command))
        {
            var dialogs = await DialogProbe.WaitAsync(context.Session.RequirePage(), d => d.Count > 0, context.Session.Settings.ElementTimeoutMs, 0, cancellationToken)
                .ConfigureAwait(false);
            if (dialogs.Count == 0)
            {
                throw new CommandFailedException("'remember dialog': no dialog is shown.");
            }

            context.Session.Variables[CaseVariables.NameOf(context.Command.ValueAt(2)!)] = dialogs[^1].Text;
            return;
        }

        var value = await context.Target<IValueElement>().GetValueAsStringAsync(cancellationToken).ConfigureAwait(false);
        context.Session.Variables[CaseVariables.NameOf(context.Command.ValueAt(2)!)] = value ?? string.Empty;
    }
}

/// <summary>
/// Keeps the Id of the one record matching a filter in a case variable - a record a page or a process
/// created: <c>remember-record UsrOrder UsrName=Bed 1 as $order</c>. No match and several matches both fail.
/// </summary>
[Command("remember-record", Validator = typeof(RememberRecordValidator), Usage = "remember-record <object> Column=Value;... as $name")]
public sealed class RememberRecordCommand : ICommand
{
    /// <summary>Reads the Id into the variable.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var entity = context.Command.ValueAt(0)!;
        var asAt = DataShapes.LastIndexOf(context.Command, "as");
        var filter = CheckRecordCommand.BuildFilter(context.Assignments(context.Command.Arguments.Skip(1).Take(asAt - 1)), context.Session.StaticValues);
        var rows = await context.Session.QueryRecordsAsync(entity, new[] { "Id" }, filter, 2, cancellationToken).ConfigureAwait(false);

        if (rows.Count != 1)
        {
            throw new CommandFailedException("'" + entity + "' where " + filter + (rows.Count == 0 ? ": no such record." : ": more than one record; the filter must name one."));
        }

        context.Session.Variables[CaseVariables.NameOf(context.Command.ValueAt(asAt + 1)!)] = rows[0]["Id"];
    }
}

/// <summary>Counts the matching records: <c>check-count UsrOrderLog UsrOrder=$Order eq 1</c>.</summary>
[Command("check-count", Validator = typeof(CountCheckValidator), Usage = "check-count <object> Column=Value;... eq|ne|gt|ge|lt|le <number>")]
public sealed class CheckCountCommand : ICommand
{
    /// <summary>Counts over OData and compares.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var entity = context.Command.ValueAt(0)!;
        var count = context.Command.ArgumentCount;
        var filter = CheckRecordCommand.BuildFilter(context.Assignments(context.Command.Arguments.Skip(1).Take(count - 3)), context.Session.StaticValues);
        var op = context.Command.ValueAt(count - 2)!.ToLowerInvariant();
        var expected = context.Substitute(context.Command.ValueAt(count - 1)!);

        var actual = (await context.Session.CountRecordsAsync(entity, filter, cancellationToken).ConfigureAwait(false))
            .ToString(CultureInfo.InvariantCulture);
        if (!ValueComparer.Satisfies(ValueKind.Number, actual, expected, op))
        {
            throw new CommandFailedException("'" + entity + "' where " + filter + " has " + actual + " record(s), which is not " + op + " " + expected + ".");
        }
    }
}

/// <summary>
/// No two matching records share the column's value - two records saved at once got different numbers:
/// <c>check-distinct UsrOrder UsrNumber where UsrName=Bed</c>. Reads at most <see cref="Limit"/> records.
/// </summary>
[Command("check-distinct", Validator = typeof(DistinctCheckValidator), Usage = "check-distinct <object> <column> where Column=Value;...")]
public sealed class CheckDistinctCommand : ICommand
{
    /// <summary>How many records are compared at most.</summary>
    public const int Limit = 5000;

    /// <summary>Reads the column of every matching record and reports the repeated values.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var entity = context.Command.ValueAt(0)!;
        var column = context.Command.ValueAt(1)!;
        var filter = CheckRecordCommand.BuildFilter(context.Assignments(context.Command.Arguments.Skip(3)), context.Session.StaticValues);
        var rows = await context.Session.QueryRecordsAsync(entity, new[] { column }, filter, Limit, cancellationToken).ConfigureAwait(false);

        var repeated = rows.GroupBy(r => r[column], StringComparer.Ordinal).Where(g => g.Count() > 1)
            .Select(g => "\"" + g.Key + "\" x" + g.Count()).ToArray();
        if (repeated.Length > 0)
        {
            throw new CommandFailedException("'" + entity + "' where " + filter + ": " + column + " repeats in " + rows.Count + " record(s): " +
                                             string.Join(", ", repeated.Take(10)) + ".");
        }
    }
}
