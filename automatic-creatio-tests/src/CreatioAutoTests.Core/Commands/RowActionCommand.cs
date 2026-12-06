using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Validation;
using CreatioAutoTests.Validation.Validators;

namespace CreatioAutoTests.Commands;

/// <summary>
/// Runs an action on one row of a Classic detail (S63-T01): the row is selected, then the action of that caption is clicked - the
/// button beside the row of a detail that edits in place, else the item of the detail's tools menu, which acts on the selected row.
///   row-action Activities Title=UsrTest_Call "Copy"
///   row-action Activities Title=UsrTest_Call "Delete"
///   answer "Yes"
/// A dialog the action raises (the delete confirmation) is left for 'check dialog' and 'answer'; a page it opens for 'on'.
/// </summary>
[Command("row-action", Validator = typeof(RowActionValidator), SupportedTargets = new[] { typeof(IRowActionable) },
    Usage = "row-action <code> Column=Value;Column=Value \"<item>\"")]
public sealed class RowActionCommand : ICommand
{
    /// <summary>Selects the row and clicks its action.</summary>
    public Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var count = context.Command.ArgumentCount;
        return context.Target<IRowActionable>().RowActionAsync(
            RowCommands.Cells(context, context.Command.Arguments.Skip(1).Take(count - 2)), context.ResolveValue(count - 1), cancellationToken);
    }
}

/// <summary>Shape of 'row-action': a detail with row actions, the cells that name the row and the quoted caption of the action.</summary>
public sealed class RowActionValidator : ICommandValidator
{
    /// <summary>Validates the target, the cells and the caption.</summary>
    public ValidationResult Validate(ParsedCommand command, ValidationContext context)
    {
        if (command.ArgumentCount < 3 || command.ArgumentAt(command.ArgumentCount - 1) is not { IsQuoted: true } item || string.IsNullOrWhiteSpace(item.Value))
        {
            return ValidationResult.Fail("'row-action' reads 'row-action <code> Column=Value;Column=Value \"<item>\"': the action's caption is quoted and last.");
        }

        var code = command.ValueAt(0)!;
        if (!context.TryResolve(code, out var target, out var error))
        {
            return ValidationResult.Fail("'row-action' cannot run: " + error + ".");
        }

        if (!target.Entry.Supports(typeof(IRowActionable)))
        {
            return ValidationResult.Fail("'" + code + "' is a " + target.Entry.Definition.Type + " and has no row actions.");
        }

        return RowValidation.CheckCells(code, target, command.Arguments.Skip(1).Take(command.ArgumentCount - 2).ToArray()) ?? ValidationResult.Ok(target);
    }
}
