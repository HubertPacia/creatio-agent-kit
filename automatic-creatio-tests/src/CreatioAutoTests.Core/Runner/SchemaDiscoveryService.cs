using CreatioAutoTests.Analysis;
using CreatioAutoTests.Session;

namespace CreatioAutoTests.Runner;

/// <summary>One page schema, with the address that opens it.</summary>
/// <param name="Name">Schema name, as used in a page address.</param>
/// <param name="AddressTemplate">Address to analyse, with a placeholder for the record.</param>
/// <param name="Kind">What the schema is to its object (<c>section</c>, <c>card</c>, <c>detail</c>, <c>form page</c>, <c>list page</c>); null in a plain listing.</param>
public sealed record PageSchema(string Name, string AddressTemplate, string? Kind = null);

/// <summary>
/// Lists the Freedom UI page schemas an instance has.
///
/// Analysing a page needs its schema name, and the name is rarely what you would guess: contacts
/// live on <c>Contacts_FormPage</c>, plural, while <c>ContactPageV2</c> is the classic UI page for
/// the same entity. Nothing in the browser shows the list, so it is read over OData.
/// </summary>
public sealed class SchemaDiscoveryService
{
    /// <summary>Suffix of a Freedom UI form page schema.</summary>
    public const string FormPageSuffix = "_FormPage";

    /// <summary>Suffix of a Freedom UI list page schema.</summary>
    public const string ListPageSuffix = "_ListPage";

    private readonly CreatioODataClient _client;

    /// <summary>Creates the service over an OData client for the configured instance.</summary>
    /// <param name="client">Reads <c>SysSchema</c> as an authenticated user.</param>
    public SchemaDiscoveryService(CreatioODataClient client)
    {
        _client = client ?? throw new ArgumentNullException(nameof(client));
    }

    /// <summary>
    /// Finds page schemas whose name ends with <paramref name="suffix"/>, optionally narrowed to
    /// those containing <paramref name="term"/>.
    /// </summary>
    /// <param name="term">Substring to match, case-insensitively; all schemas when null.</param>
    /// <param name="suffix">Schema suffix to look for, defaulting to form pages.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    /// <returns>Distinct schemas, ordered by name. Creatio stores several rows per schema.</returns>
    public async Task<IReadOnlyList<PageSchema>> FindAsync(
        string? term = null,
        string suffix = FormPageSuffix,
        CancellationToken cancellationToken = default)
    {
        var rows = await _client
            .QueryAsync(
                "SysSchema",
                select: new[] { "Name" },
                filter: "contains(Name,'" + suffix + "')",
                top: 2000,
                cancellationToken: cancellationToken)
            .ConfigureAwait(false);

        var names = rows
            .Select(r => r.TryGetProperty("Name", out var n) ? n.GetString() : null)
            .Where(n => !string.IsNullOrWhiteSpace(n) && n!.EndsWith(suffix, StringComparison.Ordinal))
            .Select(n => n!)
            .Distinct(StringComparer.Ordinal)
            .Where(n => term is null || n.Contains(term, StringComparison.OrdinalIgnoreCase))
            .OrderBy(n => n, StringComparer.Ordinal)
            .ToArray();

        return names.Select(n => new PageSchema(n, BuildAddress(n, suffix))).ToArray();
    }

    /// <summary>
    /// Finds Classic UI page schemas: client schemas named <c>...Page</c>, <c>...PageV2</c> or
    /// <c>...1Page</c>, which is how the section wizard and the platform name them. Freedom UI form
    /// and list pages are excluded by their suffixes.
    /// </summary>
    /// <param name="term">Substring to match, case-insensitively; all schemas when null.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task<IReadOnlyList<PageSchema>> FindClassicAsync(
        string? term = null,
        CancellationToken cancellationToken = default)
    {
        var rows = await _client
            .QueryAsync(
                "SysSchema",
                select: new[] { "Name" },
                filter: "contains(Name,'Page')",
                top: 5000,
                cancellationToken: cancellationToken)
            .ConfigureAwait(false);

        var names = rows
            .Select(r => r.TryGetProperty("Name", out var n) ? n.GetString() : null)
            .Where(n => !string.IsNullOrWhiteSpace(n))
            .Select(n => n!)
            .Where(IsClassicPageName)
            .Distinct(StringComparer.Ordinal)
            .Where(n => term is null || n.Contains(term, StringComparison.OrdinalIgnoreCase))
            .OrderBy(n => n, StringComparer.Ordinal)
            .ToArray();

        return names.Select(n => new PageSchema(n, PagePath.ClassicCardRoute + n + "/edit/<recordId>")).ToArray();
    }

    /// <summary>
    /// Finds the schemas bound to an object: what the section wizard shows for it. The oracle is the SQL below, which the
    /// OData reads here repeat table by table (SysModuleEntity holds the object's UId, SysModule and SysModuleEdit point at it):
    /// <code>
    /// -- section and cards: Freedom (…_ListPage, …_FormPage) and Classic (…SectionV2, …PageV2)
    /// select sec."Name", card."Name" from "SysModule" m
    ///   join "SysModuleEntity" me on me."Id" = m."SysModuleEntityId"
    ///   join "SysSchema" ent on ent."UId" = me."SysEntitySchemaUId" and ent."Name" = '&lt;Object&gt;'
    ///   left join "SysSchema" sec on sec."UId" = m."SectionSchemaUId"
    ///   left join "SysSchema" card on card."UId" = m."CardSchemaUId";
    /// select card."Name" from "SysModuleEdit" e
    ///   join "SysModuleEntity" me on me."Id" = e."SysModuleEntityId"
    ///   join "SysSchema" ent on ent."UId" = me."SysEntitySchemaUId" and ent."Name" = '&lt;Object&gt;'
    ///   join "SysSchema" card on card."UId" = e."CardSchemaUId";
    /// -- details: the object's own, and any whose schema name starts with the object
    /// select d."Name" from "SysDetail" sd join "SysSchema" d on d."UId" = sd."DetailSchemaUId"
    ///   left join "SysSchema" ent on ent."UId" = sd."EntitySchemaUId"
    ///   where ent."Name" = '&lt;Object&gt;' or d."Name" like '&lt;Object&gt;%';
    /// </code>
    /// </summary>
    /// <param name="entity">Object (entity schema) name, for example <c>Account</c>.</param>
    /// <param name="classic">Classic UI schemas (section, cards, details) instead of the Freedom form and list pages.</param>
    /// <param name="term">Substring to match, case-insensitively; all schemas of the object when null.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task<IReadOnlyList<PageSchema>> FindByEntityAsync(
        string entity,
        bool classic = false,
        string? term = null,
        CancellationToken cancellationToken = default)
    {
        // the layers of an object that replace it carry UIds of their own; SysModuleEntity points at the base one
        var entityRows = await _client.QueryAsync("SysSchema", new[] { "UId" },
            "Name eq '" + entity.Replace("'", "''") + "' and ManagerName eq 'EntitySchemaManager' and ExtendParent eq false", 20,
            cancellationToken).ConfigureAwait(false);
        var entityUId = entityRows.Select(r => Text(r, "UId")).FirstOrDefault(u => u is not null);
        if (entityUId is null)
        {
            return Array.Empty<PageSchema>();
        }

        var bound = await _client.QueryAsync("SysModuleEntity", new[] { "Id" }, "SysEntitySchemaUId eq " + entityUId, 50,
            cancellationToken).ConfigureAwait(false);
        var boundFilter = string.Join(" or ", bound.Select(r => "SysModuleEntity/Id eq " + Text(r, "Id")));

        var modules = boundFilter.Length == 0
            ? Array.Empty<System.Text.Json.JsonElement>()
            : await _client.QueryAsync("SysModule", new[] { "SectionSchemaUId", "CardSchemaUId" }, boundFilter, 200, cancellationToken).ConfigureAwait(false);
        var edits = boundFilter.Length == 0
            ? Array.Empty<System.Text.Json.JsonElement>()
            : await _client.QueryAsync("SysModuleEdit", new[] { "CardSchemaUId" }, boundFilter, 200, cancellationToken).ConfigureAwait(false);
        var details = classic
            ? await _client.QueryAsync("SysDetail", new[] { "DetailSchemaUId", "EntitySchemaUId" }, null, 5000, cancellationToken).ConfigureAwait(false)
            : Array.Empty<System.Text.Json.JsonElement>();

        var names = new Dictionary<string, string>(StringComparer.OrdinalIgnoreCase);
        if (classic)
        {
            // the details named after the object, by one read of the client schemas that start with its name
            var prefixed = await _client.QueryAsync("SysSchema", new[] { "UId", "Name" },
                "startswith(Name,'" + entity.Replace("'", "''") + "') and ManagerName eq 'ClientUnitSchemaManager' and ExtendParent eq false", 2000,
                cancellationToken).ConfigureAwait(false);
            foreach (var row in prefixed)
            {
                if (Text(row, "UId") is { } uid && Text(row, "Name") is { } name)
                {
                    names[uid] = name;
                }
            }

            details = details.Where(r => Text(r, "EntitySchemaUId") is { } e && string.Equals(e, entityUId, StringComparison.OrdinalIgnoreCase)
                                         || Text(r, "DetailSchemaUId") is { } d && names.ContainsKey(d)).ToArray();
        }

        var uids = modules.SelectMany(r => new[] { Text(r, "SectionSchemaUId"), Text(r, "CardSchemaUId") })
            .Concat(edits.Select(r => Text(r, "CardSchemaUId")))
            .Concat(details.Select(r => Text(r, "DetailSchemaUId")))
            .Where(u => u is not null && !names.ContainsKey(u)).Select(u => u!).Distinct().ToArray();
        foreach (var chunk in uids.Chunk(10))  // the server refuses a filter of more than 100 nodes
        {
            var rows = await _client.QueryAsync("SysSchema", new[] { "UId", "Name" }, string.Join(" or ", chunk.Select(u => "UId eq " + u)), 400,
                cancellationToken).ConfigureAwait(false);
            foreach (var row in rows)
            {
                if (Text(row, "UId") is { } uid && Text(row, "Name") is { } name)
                {
                    names[uid] = name;
                }
            }
        }

        string? NameOf(string? uid) => uid is not null && names.TryGetValue(uid, out var n) ? n : null;
        return Compose(
            entity,
            classic,
            term,
            modules.Select(r => (NameOf(Text(r, "SectionSchemaUId")), NameOf(Text(r, "CardSchemaUId")))).ToArray(),
            edits.Select(r => NameOf(Text(r, "CardSchemaUId"))).ToArray(),
            details.Select(r => (NameOf(Text(r, "DetailSchemaUId")), Text(r, "EntitySchemaUId") is { } e && string.Equals(e, entityUId, StringComparison.OrdinalIgnoreCase))).ToArray());
    }

    /// <summary>
    /// Sorts the names read for an object into the schemas the section wizard shows. Freedom UI: the list and form pages.
    /// Classic UI: the section, the cards, and the details bound to the object or named after it.
    /// </summary>
    internal static IReadOnlyList<PageSchema> Compose(
        string entity,
        bool classic,
        string? term,
        IEnumerable<(string? Section, string? Card)> modules,
        IEnumerable<string?> editCards,
        IEnumerable<(string? Name, bool OfEntity)> details)
    {
        var found = new Dictionary<string, PageSchema>(StringComparer.Ordinal);
        void Add(string? name, string kind, string address)
        {
            if (!string.IsNullOrWhiteSpace(name) && (term is null || name.Contains(term, StringComparison.OrdinalIgnoreCase)))
            {
                found.TryAdd(name, new PageSchema(name, address, kind));
            }
        }

        bool Freedom(string name) => name.EndsWith(FormPageSuffix, StringComparison.Ordinal) || name.EndsWith(ListPageSuffix, StringComparison.Ordinal);

        var cards = modules.Select(m => m.Card).Concat(editCards);
        if (!classic)
        {
            foreach (var section in modules.Select(m => m.Section).Where(n => n is not null && n.EndsWith(ListPageSuffix, StringComparison.Ordinal)))
            {
                Add(section, "list page", BuildAddress(section!, ListPageSuffix));
            }

            foreach (var card in cards.Where(n => n is not null && n.EndsWith(FormPageSuffix, StringComparison.Ordinal)))
            {
                Add(card, "form page", BuildAddress(card!, FormPageSuffix));
            }
        }
        else
        {
            foreach (var section in modules.Select(m => m.Section).Where(n => n is not null && !Freedom(n)))
            {
                Add(section, "section", "/0/Shell/#SectionModuleV2/" + section);
            }

            foreach (var card in cards.Where(n => n is not null && !Freedom(n)))
            {
                Add(card, "card", PagePath.ClassicCardRoute + card + "/edit/<recordId>");
            }

            foreach (var (name, ofEntity) in details.Where(d => d.Name is not null))
            {
                if (ofEntity || name!.StartsWith(entity, StringComparison.Ordinal))
                {
                    Add(name, "detail", "(a detail: it opens inside a card page)");
                }
            }
        }

        return found.Values.OrderBy(s => s.Kind, StringComparer.Ordinal).ThenBy(s => s.Name, StringComparer.Ordinal).ToArray();
    }

    private static string? Text(System.Text.Json.JsonElement row, string property) =>
        row.TryGetProperty(property, out var value) && value.ValueKind == System.Text.Json.JsonValueKind.String ? value.GetString() : null;

    /// <summary>Whether a schema name is spelled the way Classic UI pages are.</summary>
    internal static bool IsClassicPageName(string name) =>
        !name.Contains('_')
        && (name.EndsWith("Page", StringComparison.Ordinal) || name.EndsWith("PageV2", StringComparison.Ordinal))
        && !name.StartsWith("Base", StringComparison.Ordinal);

    /// <summary>
    /// Builds the address that opens a schema. A form page needs a record; a list page does not.
    /// </summary>
    /// <param name="schema">Schema name.</param>
    /// <param name="suffix">Suffix the schema was found by.</param>
    public static string BuildAddress(string schema, string suffix) =>
        suffix == ListPageSuffix
            ? "/0/Shell/#Section/" + schema
            : PagePath.CardRoute + schema + "/edit/<recordId>";
}
