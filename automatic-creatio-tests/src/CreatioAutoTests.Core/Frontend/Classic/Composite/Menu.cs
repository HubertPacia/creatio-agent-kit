using Microsoft.Playwright;

namespace CreatioAutoTests.Frontend
{
    /// <summary>The element owns a dropdown menu it opens itself: a Classic detail's tools button (<c>menu &lt;Detail&gt; "Delete"</c>, S63-T01).</summary>
    public interface IMenuHolder : IUiElement
    {
        /// <summary>Opens the element's menu; the items are then picked by caption.</summary>
        Task OpenMenuAsync(CancellationToken cancellationToken = default);
    }

    /// <summary>The element runs an action on one of its rows: the row is selected and the item of its actions menu clicked (<c>row-action</c>, S63-T01).</summary>
    public interface IRowActionable : IRowed
    {
        /// <summary>Selects the matching row and clicks its action <paramref name="item"/>; a dialog the action raises is left for <c>answer</c>.</summary>
        Task RowActionAsync(IReadOnlyList<Execution.RecordAssignment> cells, string item, CancellationToken cancellationToken = default);
    }
}

namespace CreatioAutoTests.Frontend.Classic.Composite
{
    /// <summary>
    /// A Classic dropdown menu (Ext <c>Terrasoft.Menu</c>) rendered into the body: one <c>li.menu-item</c> per item, its caption as
    /// <c>data-item-marker</c>. An item with sub-items opens its own menu when pointed at. Captions are matched case-blind, as <c>answer</c> does.
    /// </summary>
    public static class ClassicMenu
    {
        private const string ItemSelector = "li.menu-item[data-item-marker]";
        private const int PollMs = 150;

        /// <summary>Clicks the items of <paramref name="path"/> in an open menu, one level each; a missing item fails listing the items shown.</summary>
        public static async Task PickAsync(IPage page, IReadOnlyList<string> path, int timeoutMs, CancellationToken cancellationToken = default)
        {
            for (var level = 0; level < path.Count; level++)
            {
                var item = await WaitForItemAsync(page, path[level], timeoutMs, cancellationToken).ConfigureAwait(false);
                if (item is null)
                {
                    var shown = await ShownAsync(page).ConfigureAwait(false);
                    throw new InvalidOperationException("The menu has no item \"" + path[level] + "\"" + (level > 0 ? " under \"" + path[level - 1] + "\"" : string.Empty) +
                                                        "; it shows " + (shown.Count == 0 ? "nothing" : string.Join(", ", shown.Select(s => "\"" + s + "\""))) + ".");
                }

                if (level < path.Count - 1)
                {
                    // a sub-menu opens when its item is pointed at; the click is for a build that opens it only on a click
                    await item.HoverAsync(new LocatorHoverOptions { Timeout = timeoutMs }).ConfigureAwait(false);
                    if (await WaitForItemAsync(page, path[level + 1], 1500, cancellationToken).ConfigureAwait(false) is null)
                    {
                        await item.ClickAsync(new LocatorClickOptions { Timeout = timeoutMs }).ConfigureAwait(false);
                    }

                    continue;
                }

                await item.ClickAsync(new LocatorClickOptions { Timeout = timeoutMs }).ConfigureAwait(false);
            }
        }

        /// <summary>The captions of the visible items, in order.</summary>
        public static async Task<IReadOnlyList<string>> ShownAsync(IPage page)
        {
            try
            {
                return await page.Locator(ItemSelector + ":visible").EvaluateAllAsync<string[]>("els => els.map(e => e.getAttribute('data-item-marker'))")
                    .ConfigureAwait(false);
            }
            catch (PlaywrightException)
            {
                return Array.Empty<string>();
            }
        }

        private static async Task<ILocator?> WaitForItemAsync(IPage page, string caption, int timeoutMs, CancellationToken cancellationToken)
        {
            var deadline = DateTime.UtcNow.AddMilliseconds(timeoutMs);
            while (true)
            {
                var items = page.Locator(ItemSelector + ":visible");
                var count = await items.CountAsync().ConfigureAwait(false);
                for (var i = 0; i < count; i++)
                {
                    var marker = await items.Nth(i).GetAttributeAsync("data-item-marker").ConfigureAwait(false) ?? string.Empty;
                    if (string.Equals(marker.Trim(), caption.Trim(), StringComparison.OrdinalIgnoreCase))
                    {
                        return items.Nth(i);
                    }
                }

                if (DateTime.UtcNow > deadline)
                {
                    return null;
                }

                await Task.Delay(PollMs, cancellationToken).ConfigureAwait(false);
            }
        }
    }
}
