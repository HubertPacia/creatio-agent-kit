namespace CreatioAutoTests.Frontend.Classic.Fields;

/// <summary>
/// Classic phone input (<c>PhoneEdit</c>): a text input whose mask the control applies, so the text is read and
/// written the way a user would type it. Registered as <c>Phone</c>, the name of its Freedom UI twin. The page renders
/// the control under a <c>TextEdit</c> id, so both suffixes address it.
/// </summary>
[UiElement("Phone", Generation = UiGeneration.ClassicUI, Controls = new[] { "PhoneEdit", "TextEdit" },
    ValueKind = ValueKind.Text, Options = typeof(ClassicElementOptions))]
public sealed class PhoneField : ClassicFieldBase
{
    /// <summary>Initializes a Classic phone input.</summary>
    public PhoneField(ElementRuntimeContext context) : base(context)
    {
    }

    /// <summary>Reads the input's text as the user sees it.</summary>
    public override async Task<string?> GetValueAsStringAsync(CancellationToken cancellationToken = default)
    {
        if (!await ExistsAsync(cancellationToken).ConfigureAwait(false))
        {
            throw NotFound();
        }

        return await ValueLocator.InputValueAsync().ConfigureAwait(false);
    }

    /// <summary>Replaces the text and commits it.</summary>
    public override async Task SetValueFromStringAsync(string value, CancellationToken cancellationToken = default)
    {
        if (!await ExistsAsync(cancellationToken).ConfigureAwait(false))
        {
            throw NotFound();
        }

        await FillAndCommitAsync(ValueLocator, value).ConfigureAwait(false);
    }
}
