using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Frontend.Classic.Composite;
using CreatioAutoTests.Validation;

namespace CreatioAutoTests.Commands;

/// <summary>
/// Opens the dropdown of a Classic button (the page's actions menu) or of a detail (its tools button) and clicks an item by its caption,
/// then the sub-item when one is given (S63-T01):
///   menu actions "Run process" "UsrClassicProbe_Process"
///   menu ActivityDetailV2 "Sort by" "Title"
/// Captions are case-blind; a missing item fails naming the items the menu shows. What the item opens is read by the next lines.
/// </summary>
[Command("menu", Validator = typeof(MenuValidator), SupportedTargets = new[] { typeof(IClickable), typeof(IMenuHolder) },
    Usage = "menu <code> \"<item>\" [\"<sub-item>\"]")]
public sealed class MenuCommand : ICommand
{
    /// <summary>Opens the menu and picks the path.</summary>
    public async Task ExecuteAsync(CommandContext context, CancellationToken cancellationToken = default)
    {
        var target = context.Target<IUiElement>();
        if (target is IMenuHolder holder)
        {
            await holder.OpenMenuAsync(cancellationToken).ConfigureAwait(false);
        }
        else
        {
            await ((IClickable)target).ClickAsync(cancellationToken).ConfigureAwait(false);
        }

        var path = Enumerable.Range(1, context.Command.ArgumentCount - 1).Select(context.ResolveValue).ToArray();
        await ClassicMenu.PickAsync(context.Session.RequirePage(), path, context.Session.Settings.ElementTimeoutMs, cancellationToken).ConfigureAwait(false);
    }
}

/// <summary>Shape of 'menu': a code that opens a menu (a button or a menu holder) and one or two quoted captions.</summary>
public sealed class MenuValidator : ICommandValidator
{
    /// <summary>Validates the target and the captions.</summary>
    public ValidationResult Validate(ParsedCommand command, ValidationContext context)
    {
        if (command.ArgumentCount is < 2 or > 3 || command.Arguments.Skip(1).Any(a => !a.IsQuoted || string.IsNullOrWhiteSpace(a.Value)))
        {
            return ValidationResult.Fail("'menu' reads 'menu <code> \"<item>\" [\"<sub-item>\"]': the captions are quoted.");
        }

        var code = command.ValueAt(0)!;
        if (!context.TryResolve(code, out var target, out var error))
        {
            return ValidationResult.Fail("'menu' cannot run: " + error + ".");
        }

        return target.Entry.Supports(typeof(IClickable)) || target.Entry.Supports(typeof(IMenuHolder))
            ? ValidationResult.Ok(target)
            : ValidationResult.Fail("'" + code + "' is a " + target.Entry.Definition.Type + " and opens no menu.");
    }
}
