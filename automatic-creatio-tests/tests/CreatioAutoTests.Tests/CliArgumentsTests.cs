using CreatioAutoTests.Runner;

namespace CreatioAutoTests.Tests;

[TestFixture]
public sealed class CliArgumentsTests
{
    [Test]
    public void Global_options_may_come_before_the_command()
    {
        var cli = CliArguments.Parse(new[] { "--root", "some-dir", "schemas", "Order", "--classic" });

        Assert.Multiple(() =>
        {
            Assert.That(cli.KnownCommand, Is.EqualTo("schemas"));
            Assert.That(cli.Argument, Is.EqualTo("Order"));
            Assert.That(cli.Option("--root"), Is.EqualTo("some-dir"));
        });
    }

    [Test]
    public void The_text_is_read_before_or_after_the_classic_flag()
    {
        Assert.Multiple(() =>
        {
            Assert.That(CliArguments.Parse(new[] { "schemas", "--classic", "Order" }).Argument, Is.EqualTo("Order"));
            Assert.That(CliArguments.Parse(new[] { "schemas", "Order", "--classic" }).Argument, Is.EqualTo("Order"));
        });
    }

    [Test]
    public void The_entity_value_is_not_taken_for_the_text()
    {
        var cli = CliArguments.Parse(new[] { "schemas", "--entity", "Account", "--classic" });

        Assert.Multiple(() =>
        {
            Assert.That(cli.Argument, Is.Null);
            Assert.That(cli.Option("--entity"), Is.EqualTo("Account"));
            Assert.That(cli.SchemasError(), Is.Null);
        });
    }

    [Test]
    public void An_unknown_option_after_schemas_is_an_error_not_the_default_list()
    {
        var cli = CliArguments.Parse(new[] { "schemas", "--entty", "Account" });

        Assert.That(cli.SchemasError(), Does.Contain("--entty"));
    }

    [Test]
    public void A_second_search_text_is_an_error()
    {
        Assert.That(CliArguments.Parse(new[] { "schemas", "A", "B" }).SchemasError(), Is.Not.Null);
    }

    /// <summary>The old parser took a global option's value for the command and ran the test runner with 0 cases.</summary>
    [Test]
    public void A_word_that_is_no_command_is_unknown_and_a_bare_run_has_none()
    {
        Assert.Multiple(() =>
        {
            Assert.That(CliArguments.Parse(new[] { "--root", "dir", "schema" }).UnknownCommand, Is.True);
            Assert.That(CliArguments.Parse(new[] { "--validate-only", "--filter", "012" }).Command, Is.Null);
        });
    }
}

[TestFixture]
public sealed class EntitySchemasTests
{
    private static readonly (string?, string?)[] Modules =
    {
        ("Accounts_ListPage", "Accounts_FormPage"),
        ("AccountSectionV2", null),
    };

    [Test]
    public void Freedom_lists_the_form_and_list_pages_of_the_object()
    {
        var found = SchemaDiscoveryService.Compose("Account", false, null, Modules, new string?[] { "AccountPageV2" }, Array.Empty<(string?, bool)>());

        Assert.That(found.Select(s => s.Name + ":" + s.Kind), Is.EquivalentTo(new[] { "Accounts_FormPage:form page", "Accounts_ListPage:list page" }));
    }

    [Test]
    public void Classic_lists_the_section_the_cards_and_the_details_of_or_named_after_the_object()
    {
        var details = new (string?, bool)[]
        {
            ("AccountAddressDetailV2", true),
            ("AccountContactsDetailV2", false),
            ("ContactCareerDetailV2", false),
        };

        var found = SchemaDiscoveryService.Compose("Account", true, null, Modules, new string?[] { "AccountPageV2", null }, details);

        Assert.That(found.Select(s => s.Name + ":" + s.Kind), Is.EquivalentTo(new[]
        {
            "AccountSectionV2:section", "AccountPageV2:card", "AccountAddressDetailV2:detail", "AccountContactsDetailV2:detail",
        }));
    }

    [Test]
    public void The_text_narrows_the_list_of_an_object()
    {
        var found = SchemaDiscoveryService.Compose("Account", true, "section", Modules, new string?[] { "AccountPageV2" }, Array.Empty<(string?, bool)>());

        Assert.That(found.Select(s => s.Name), Is.EqualTo(new[] { "AccountSectionV2" }));
    }
}
