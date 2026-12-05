namespace CreatioAutoTests.Frontend.Classic.Fields;

/// <summary>
/// Classic long text: <c>MemoEdit</c> is a plain textarea, which reads and writes like the single-line input;
/// <c>HtmlEdit</c> is an HTML editor with no value in the DOM to fill, so it is read from the page's view model
/// (the HTML as stored) and written through the control's own <c>setValue</c>. Registered as <c>RichText</c> so a
/// page file names the long-text column the same way in both generations.
/// </summary>
[UiElement("RichText", Generation = UiGeneration.ClassicUI, Controls = new[] { "MemoEdit", "HtmlEdit" },
    ValueKind = ValueKind.Text, Options = typeof(ClassicElementOptions))]
public sealed class RichTextField : ClassicFieldBase
{
    /// <summary>Initializes a Classic memo textarea or HTML editor.</summary>
    public RichTextField(ElementRuntimeContext context) : base(context)
    {
    }

    /// <summary>Reads the textarea's text, or the HTML editor's stored value.</summary>
    public override async Task<string?> GetValueAsStringAsync(CancellationToken cancellationToken = default)
    {
        if (!await ExistsAsync(cancellationToken).ConfigureAwait(false))
        {
            throw NotFound();
        }

        return await IsHtmlEditorAsync().ConfigureAwait(false)
            ? (await ReadModelValueAsync().ConfigureAwait(false)).Text
            : await ValueLocator.InputValueAsync().ConfigureAwait(false);
    }

    /// <summary>Replaces the text and commits it.</summary>
    public override async Task SetValueFromStringAsync(string value, CancellationToken cancellationToken = default)
    {
        if (!await ExistsAsync(cancellationToken).ConfigureAwait(false))
        {
            throw NotFound();
        }

        if (await IsHtmlEditorAsync().ConfigureAwait(false))
        {
            await EvaluateOnComponentAsync("(c, v) => { c.setValue(v); return true; }", value ?? string.Empty).ConfigureAwait(false);
            return;
        }

        await FillAndCommitAsync(ValueLocator, value).ConfigureAwait(false);
    }

    private async Task<bool> IsHtmlEditorAsync() =>
        (await ResolveComponentIdAsync().ConfigureAwait(false))?.EndsWith("HtmlEdit", StringComparison.Ordinal) == true;
}
