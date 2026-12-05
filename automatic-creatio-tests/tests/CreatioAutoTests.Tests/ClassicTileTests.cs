using CreatioAutoTests.Analysis;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend.Classic.Composite;

namespace CreatioAutoTests.Tests;

[TestFixture]
public sealed class ClassicTileTests
{
    private const string Tile =
        "<div class=\"grid-row grid-pad grid-active-selectable\" id=\"r1\"><div class=\"grid-row grid-module\">" +
        "<div class=\"grid-tile-title\"><span>UsrOrder 1</span></div>" +
        "<div class=\"grid-tile-label\"><span>Account</span></div><div class=\"x\"><span>UsrAccount A</span></div>" +
        "<div><span>Status:</span></div><div><span>New</span></div></div></div>";

    private static RecordAssignment[] Cells(params (string Column, string Value)[] pairs) =>
        pairs.Select(p => new RecordAssignment(p.Column, p.Value)).ToArray();

    [Test]
    public void A_tile_reads_as_a_title_then_label_value_pairs()
    {
        var tile = ClassicTiles.Parse(Tile);

        Assert.That(tile.Title, Is.EqualTo("UsrOrder 1"));
        Assert.That(tile.Values.Select(v => v.Key + "=" + v.Value), Is.EqualTo(new[] { "Account=UsrAccount A", "Status=New" }));
        Assert.That(ClassicTiles.Describe(tile), Does.Contain("UsrOrder 1").And.Contain("Status=New"));
        Assert.That(ClassicTiles.Labels(new[] { tile }), Is.EqualTo(new[] { "Account", "Status" }));
    }

    [Test]
    public void A_tile_matches_by_label_or_by_its_primary_column_without_case()
    {
        var tile = ClassicTiles.Parse(Tile);
        var primary = new[] { "Name" };

        Assert.That(ClassicTiles.Matches(tile, primary, Cells(("name", "usrorder 1"), ("account", "UsrAccount A"))), Is.True);
        Assert.That(ClassicTiles.Matches(tile, primary, Cells(("Status", "Done"))), Is.False);
        Assert.That(ClassicTiles.Matches(tile, primary, Cells(("Owner", "x"))), Is.False);
    }

    private const string PlatformTile =
        "<div data-item-marker=\"UsrOrder 1\" class=\"grid-row grid-pad grid-active-selectable\" id=\"g-item-1\">" +
        "<div class=\"grid-row grid-module\">" +
        "<div class=\"grid-cols-10 grid-header grid-primary-column\"><a data-column=\"Name\" title=\"UsrOrder 1\"><span grid-data-type=\"title\">UsrOrder 1</span></a></div>" +
        "<div class=\"grid-cols-7\"></div></div>" +
        "<div class=\"grid-row grid-module\">" +
        "<div class=\"grid-cols-10\"><span class=\"grid-label\">Account</span><a data-column=\"Account\" title=\"UsrAccount A\"><span>UsrAccount A</span></a></div>" +
        "<div class=\"grid-cols-10\"><span class=\"grid-label\">Status</span><a data-column=\"Status\" title=\"New\">New</a></div>" +
        "</div></div>";

    [Test]
    public void A_platform_tile_is_read_by_its_data_column_attributes_and_matches_by_primary_column()
    {
        var tile = ClassicTiles.Parse(PlatformTile);

        Assert.Multiple(() =>
        {
            Assert.That(tile.Title, Is.EqualTo("UsrOrder 1"));
            Assert.That(tile.PrimaryColumn, Is.EqualTo("Name"));
            Assert.That(ClassicTiles.Labels(new[] { tile }), Is.EqualTo(new[] { "Name", "Account", "Status" }));
            Assert.That(ClassicTiles.Matches(tile, Array.Empty<string>(), Cells(("Name", "UsrOrder 1"), ("Status", "new"))), Is.True);
            Assert.That(ClassicTiles.Matches(tile, Array.Empty<string>(), Cells(("Account", "UsrAccount A"))), Is.True);
            Assert.That(ClassicTiles.Matches(tile, Array.Empty<string>(), Cells(("Name", "Other"))), Is.False);
        });
    }

    [Test]
    public void Find_row_matches_a_platform_tile_whose_row_has_no_direct_cells()
    {
        var rows = new[] { new ClassicRowData("g-item-1", Array.Empty<string>(), PlatformTile) };

        Assert.That(ClassicTiles.FindRow(rows, Array.Empty<string>(), Array.Empty<string>(), Cells(("Name", "UsrOrder 1"))), Is.EqualTo(0));
    }

    [Test]
    public void Find_row_handles_grid_rows_and_tiles_and_returns_minus_one_when_nothing_matches()
    {
        var rows = new[]
        {
            new ClassicRowData("a", new[] { "UsrOrder 2", "Done" }, string.Empty),
            new ClassicRowData("b", Array.Empty<string>(), Tile),
        };
        var columns = new[] { "Name", "Status" };

        Assert.That(ClassicTiles.FindRow(rows, columns, new[] { "Name" }, Cells(("Name", "UsrOrder 2"))), Is.EqualTo(0));
        Assert.That(ClassicTiles.FindRow(rows, columns, new[] { "Name" }, Cells(("Name", "UsrOrder 1"))), Is.EqualTo(1));
        Assert.That(ClassicTiles.FindRow(rows, columns, new[] { "Name" }, Cells(("Name", "None"))), Is.EqualTo(-1));
        Assert.That(ClassicTiles.FindRow(rows, columns, new[] { "Name" }, Cells(("Owner", "x"))), Is.EqualTo(-1));
    }

    [TestCase("/0/Shell/#Card/Usr_FormPage/edit/5d2a1c3e-0000-4000-8000-000000000001", true)]
    [TestCase("/0/Shell/#SectionModuleV2/UsrOrderSectionV2", true)]
    [TestCase("C:/Program Files/Git/0/Shell/", false)]
    [TestCase("/0/Shell/", false)]
    public void Analyse_refuses_an_address_that_is_not_a_page(string address, bool ok)
    {
        var error = PagePath.AddressError(address);

        Assert.That(error is null, Is.EqualTo(ok));
        if (!ok)
        {
            Assert.That(error, Does.Contain("MSYS_NO_PATHCONV=1"));
        }
    }
}
