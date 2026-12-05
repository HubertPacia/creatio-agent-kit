using Microsoft.Playwright;

namespace CreatioAutoTests.Frontend.Classic.Controls;

/// <summary>
/// The search box of a Classic section: the text input of the quick filter module
/// (<c>{Section}QuickFilterModuleContainer</c>). <c>set</c> types the text and presses Enter, then waits for the
/// list to settle; <c>clear</c> empties the box and presses Enter, which drops the filter. Its value is the text
/// in the box. The page schema is the section schema, as it is for the section's list.
/// </summary>
[UiElement("SectionSearch", Generation = UiGeneration.ClassicUI, Controls = new[] { "QuickFilter" },
    ValueKind = ValueKind.Text, Options = typeof(ClassicElementOptions))]
public sealed class SectionSearch : ClassicElementBase, IValueElement, IClearable
{
    private const int SettleMs = 800;
    private const int IdleWaitMs = 5000;

    /// <summary>Initializes a Classic section search box.</summary>
    public SectionSearch(ElementRuntimeContext context) : base(context, context.Definition.BindOptions<ClassicElementOptions>())
    {
    }

    /// <summary>The quick filter module's container.</summary>
    protected override string BuildSelector() => ClassicIds.Selector(ClassicIds.QuickFilter(Schema));

    /// <inheritdoc />
    protected override string LocatorDescription => ClassicIds.QuickFilter(Schema);

    /// <summary>The text input inside the container.</summary>
    protected override ILocator ValueLocator => Root.Locator("input[type=\"text\"], input:not([type])").First;

    /// <summary>The search box has no caption of its own.</summary>
    protected override ILocator LabelLocator => Root;

    /// <summary>Reads the text in the box.</summary>
    public async Task<string?> GetValueAsStringAsync(CancellationToken cancellationToken = default)
    {
        if (!await ExistsAsync(cancellationToken).ConfigureAwait(false))
        {
            throw NotFound();
        }

        return await ValueLocator.InputValueAsync().ConfigureAwait(false);
    }

    /// <summary>Types the text, presses Enter and waits for the list to settle.</summary>
    public async Task SetValueFromStringAsync(string value, CancellationToken cancellationToken = default)
    {
        if (!await ExistsAsync(cancellationToken).ConfigureAwait(false))
        {
            throw NotFound();
        }

        var input = ValueLocator;
        await input.ClickAsync(new LocatorClickOptions { Timeout = TimeoutMs }).ConfigureAwait(false);
        await input.FillAsync(value ?? string.Empty).ConfigureAwait(false);
        await input.PressAsync("Enter").ConfigureAwait(false);

        try
        {
            await Page.WaitForLoadStateAsync(LoadState.NetworkIdle, new PageWaitForLoadStateOptions { Timeout = IdleWaitMs }).ConfigureAwait(false);
        }
        catch (TimeoutException)
        {
            // A page that polls never goes idle; the pause below is the settle.
        }

        await Page.WaitForTimeoutAsync(SettleMs).ConfigureAwait(false);
    }

    /// <summary>Empties the box and applies the empty search.</summary>
    public Task ClearAsync(CancellationToken cancellationToken = default) =>
        SetValueFromStringAsync(string.Empty, cancellationToken);
}
