using System.Text;
using System.Text.RegularExpressions;
using CreatioAutoTests.Execution;

namespace CreatioAutoTests.Frontend.Classic.Composite;

/// <summary>One rendered row of a Classic list: its id, the text of its <c>grid-cols-*</c> cells and, when it has none (a tile), its HTML.</summary>
internal sealed record ClassicRowData(string Id, IReadOnlyList<string> Cells, string Html);

/// <summary>One tile of a Classic list in its tiled view: the title and the labelled values the tile renders.</summary>
/// <param name="Title">The tile's first text that is not a label: the record's primary column.</param>
/// <param name="Values">Each label with the text that follows it, in the order rendered.</param>
/// <param name="PrimaryColumn">The column name the title belongs to, when the tile carries <c>data-column</c> attributes.</param>
/// <param name="Columns">Each value by the column name (<c>data-column</c>) the tile carries, in the order rendered.</param>
internal sealed record ClassicTile(
    string Title,
    IReadOnlyList<KeyValuePair<string, string>> Values,
    string PrimaryColumn = "",
    IReadOnlyList<KeyValuePair<string, string>>? Columns = null);

/// <summary>
/// Reads the tiled view of a Classic section list or detail. A tile has no column captions and no
/// <c>grid-cols-*</c> cells, only text blocks: the title first, then <c>label value</c> pairs, a label being a text
/// whose element or an ancestor carries "label" in its class, or that ends in a colon. Pure text work on the
/// tile's HTML, so the parser is tested on a saved fragment and the browser only hands the HTML over.
/// </summary>
internal static class ClassicTiles
{
    /// <summary>Reads one tile's HTML.</summary>
    public static ClassicTile Parse(string html)
    {
        if (html.Contains("data-column=", StringComparison.Ordinal))
        {
            return ParseColumns(html);
        }

        var leaves = Leaves(html);
        var title = string.Empty;
        var values = new List<KeyValuePair<string, string>>();

        for (var i = 0; i < leaves.Count; i++)
        {
            if (leaves[i].IsLabel)
            {
                var label = leaves[i].Text.TrimEnd(':', ' ');
                var value = i + 1 < leaves.Count && !leaves[i + 1].IsLabel ? leaves[++i].Text : string.Empty;
                values.Add(new KeyValuePair<string, string>(label, value));
            }
            else if (title.Length == 0 && values.Count == 0)
            {
                title = leaves[i].Text;
            }
        }

        return new ClassicTile(title, values);
    }

    /// <summary>
    /// A Classic tile as the platform renders it: the outer row's <c>data-item-marker</c> is the title; each
    /// <c>grid-cols-*</c> cell holds a <c>span.grid-label</c> and an <c>a[data-column][title]</c>, the primary one is
    /// <c>grid-primary-column</c> with no label. The column name comes from <c>data-column</c>, never from the label.
    /// </summary>
    private static ClassicTile ParseColumns(string html)
    {
        var title = Decode(Regex.Match(html, "^\\s*<[^>]*\\bdata-item-marker=\"([^\"]*)\"").Groups[1].Value);
        var primaryColumn = string.Empty;
        var values = new List<KeyValuePair<string, string>>();
        var columns = new List<KeyValuePair<string, string>>();

        var starts = Regex.Matches(html, "<div[^>]*\\bclass=\"[^\"]*\\bgrid-cols-[^\"]*\"[^>]*>");
        for (var i = 0; i < starts.Count; i++)
        {
            var end = i + 1 < starts.Count ? starts[i + 1].Index : html.Length;
            var cell = html[starts[i].Index..end];
            var anchor = Regex.Match(cell, "<a\\b[^>]*\\bdata-column=\"([^\"]*)\"[^>]*>(.*?)</a>", RegexOptions.Singleline);
            if (!anchor.Success)
            {
                continue;
            }

            var tag = anchor.Value[..(anchor.Value.IndexOf('>') + 1)];
            var attr = Regex.Match(tag, "\\btitle=\"([^\"]*)\"");
            var value = Decode(attr.Success ? attr.Groups[1].Value : Regex.Replace(anchor.Groups[2].Value, "<[^>]+>", string.Empty));
            var column = anchor.Groups[1].Value;
            var label = Regex.Match(cell, "<span[^>]*\\bclass=\"[^\"]*\\bgrid-label\\b[^\"]*\"[^>]*>(.*?)</span>", RegexOptions.Singleline);

            if (starts[i].Value.Contains("grid-primary-column", StringComparison.Ordinal))
            {
                primaryColumn = column;
                title = title.Length > 0 ? title : value;
            }
            else
            {
                columns.Add(new KeyValuePair<string, string>(column, value));
                if (label.Success)
                {
                    values.Add(new KeyValuePair<string, string>(Decode(label.Groups[1].Value).TrimEnd(':', ' '), value));
                }
            }
        }

        return new ClassicTile(title, values, primaryColumn, columns);
    }

    private static string Decode(string text) => System.Net.WebUtility.HtmlDecode(text).Replace('\u00a0', ' ').Trim();

    /// <summary>
    /// Whether the tile holds every named cell: a column name (<c>data-column</c>) or label of the tile, the title for the
    /// tile's primary column or a column the list names as primary. Names and values compare without case.
    /// </summary>
    public static bool Matches(ClassicTile tile, IReadOnlyList<string> primaryColumns, IReadOnlyList<RecordAssignment> cells) =>
        cells.All(cell =>
        {
            var byColumn = tile.Columns?.FirstOrDefault(v => Same(v.Key, cell.Column)) ?? default;
            if (byColumn.Key is not null)
            {
                return Same(byColumn.Value, cell.Value);
            }

            var labelled = tile.Values.FirstOrDefault(v => Same(v.Key, cell.Column));
            if (labelled.Key is not null)
            {
                return Same(labelled.Value, cell.Value);
            }

            return (tile.PrimaryColumn.Length > 0 && Same(tile.PrimaryColumn, cell.Column) ||
                    primaryColumns.Any(p => Same(p, cell.Column))) && Same(tile.Title, cell.Value);
        });

    /// <summary>
    /// Index of the first row whose named cells all match, or -1. A grid row is matched by its cells at the positions
    /// of the named column captions; a row with no cells is a tile, matched by <see cref="Matches"/>.
    /// </summary>
    public static int FindRow(
        IReadOnlyList<ClassicRowData> rows,
        IReadOnlyList<string> columns,
        IReadOnlyList<string> primaryColumns,
        IReadOnlyList<RecordAssignment> cells)
    {
        var indexes = cells
            .Select(c => columns.ToList().FindIndex(k => Same(k, c.Column)))
            .ToArray();

        for (var i = 0; i < rows.Count; i++)
        {
            var row = rows[i];
            var found = row.Cells.Count > 0
                ? indexes.All(x => x >= 0) && cells.Select((c, k) => indexes[k] < row.Cells.Count && Same(row.Cells[indexes[k]], c.Value)).All(x => x)
                : Matches(Parse(row.Html), primaryColumns, cells);

            if (found)
            {
                return i;
            }
        }

        return -1;
    }

    /// <summary>The tile in the form the error message lists it: the title, then <c>label=value</c> pairs.</summary>
    public static string Describe(ClassicTile tile) =>
        string.Join(" / ", new[] { tile.PrimaryColumn.Length > 0 ? tile.PrimaryColumn + "=" + tile.Title : tile.Title }
            .Concat((tile.Columns ?? tile.Values).Select(v => v.Key + "=" + v.Value)).Where(s => s.Length > 0));

    /// <summary>The distinct column names (labels for a tile without <c>data-column</c>), primary first, in the order met: what a tiled list can be addressed by.</summary>
    public static IReadOnlyList<string> Labels(IEnumerable<ClassicTile> tiles) =>
        tiles.SelectMany(t => new[] { t.PrimaryColumn }.Concat((t.Columns ?? t.Values).Select(v => v.Key)))
            .Where(l => l.Length > 0).Distinct(StringComparer.OrdinalIgnoreCase).ToArray();

    private static bool Same(string left, string right) =>
        string.Equals(left.Trim(), right.Trim(), StringComparison.OrdinalIgnoreCase);

    private readonly record struct Leaf(string Text, bool IsLabel);

    private static List<Leaf> Leaves(string html)
    {
        var leaves = new List<Leaf>();
        var classes = new Stack<(string Tag, string Class)>();
        var text = new StringBuilder();
        var i = 0;

        void Flush()
        {
            var value = System.Net.WebUtility.HtmlDecode(text.ToString()).Replace('\u00a0', ' ').Trim();
            text.Clear();
            if (value.Length == 0)
            {
                return;
            }

            var label = value.EndsWith(':') || classes.Any(c => c.Class.Contains("label", StringComparison.OrdinalIgnoreCase));
            leaves.Add(new Leaf(value, label));
        }

        while (i < html.Length)
        {
            if (html[i] != '<')
            {
                text.Append(html[i++]);
                continue;
            }

            var end = html.IndexOf('>', i);
            if (end < 0)
            {
                break;
            }

            var tag = html[(i + 1)..end];
            i = end + 1;
            Flush();

            if (tag.StartsWith('!') || tag.StartsWith('?'))
            {
                continue;
            }

            if (tag.StartsWith('/'))
            {
                var closing = TagName(tag[1..]);
                while (classes.Count > 0 && !string.Equals(classes.Pop().Tag, closing, StringComparison.OrdinalIgnoreCase))
                {
                }

                continue;
            }

            var name = TagName(tag);
            if (tag.EndsWith('/') || name is "br" or "img" or "input" or "hr")
            {
                continue;
            }

            if (name is "script" or "style")
            {
                var close = html.IndexOf("</" + name, i, StringComparison.OrdinalIgnoreCase);
                i = close < 0 ? html.Length : html.IndexOf('>', close) + 1;
                continue;
            }

            classes.Push((name, ClassOf(tag)));
        }

        Flush();
        return leaves;
    }

    private static string TagName(string tag)
    {
        var length = 0;
        while (length < tag.Length && !char.IsWhiteSpace(tag[length]) && tag[length] != '/')
        {
            length++;
        }

        return tag[..length].ToLowerInvariant();
    }

    private static string ClassOf(string tag)
    {
        var at = tag.IndexOf("class=", StringComparison.OrdinalIgnoreCase);
        if (at < 0 || at + 6 >= tag.Length)
        {
            return string.Empty;
        }

        var quote = tag[at + 6];
        if (quote is not ('"' or '\''))
        {
            return string.Empty;
        }

        var close = tag.IndexOf(quote, at + 7);
        return close < 0 ? string.Empty : tag[(at + 7)..close];
    }
}
