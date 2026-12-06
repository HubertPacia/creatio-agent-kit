using System.Net;
using System.Text.Json;
using System.Web;
using CreatioAutoTests.Configuration;
using Microsoft.Extensions.Logging;

namespace CreatioAutoTests.Session;

/// <summary>
/// Reads Creatio data over OData as an authenticated user.
///
/// The framework drives a browser for everything a test asserts. This exists for the questions a
/// browser cannot answer cheaply, such as which page schemas an instance has — knowledge you need
/// before you can analyse a page at all.
/// </summary>
public sealed class CreatioODataClient : IDisposable
{
    private readonly EnvironmentConfig _environment;
    private readonly SiteConfig _site;
    private readonly ILogger<CreatioODataClient> _logger;
    private readonly CookieContainer _cookies = new();
    private readonly HttpMessageHandler _handler;
    private readonly HttpClient _client;
    private readonly RunSettings _settings;
    private readonly HttpMessageHandler? _injected;
    private readonly Dictionary<string, CreatioODataClient> _byUser = new(StringComparer.OrdinalIgnoreCase);

    private string? _username;
    private bool _authenticated;
    private string? _csrf;

    /// <summary>Creates a client for the configured instance.</summary>
    /// <param name="environment">Instance address and the users that may sign in to it.</param>
    /// <param name="site">Service paths shared by every environment.</param>
    /// <param name="logger">Receives the progress of each request.</param>
    public CreatioODataClient(
        EnvironmentConfig environment,
        SiteConfig site,
        ILogger<CreatioODataClient> logger)
        : this(environment, site, logger, null)
    {
    }

    /// <summary>
    /// Creates a client over a given message handler, so that the shape of every request can be checked
    /// without an instance. The CSRF value of the login is then read from the answer's headers.
    /// </summary>
    /// <param name="environment">Instance address and the users that may sign in to it.</param>
    /// <param name="site">Service paths shared by every environment.</param>
    /// <param name="logger">Receives the progress of each request.</param>
    /// <param name="handler">Sends the requests; null for the real one with a cookie container.</param>
    /// <param name="settings">Run settings for the HTTP timeout; null uses the defaults.</param>
    public CreatioODataClient(
        EnvironmentConfig environment,
        SiteConfig site,
        ILogger<CreatioODataClient> logger,
        HttpMessageHandler? handler,
        RunSettings? settings = null)
    {
        _environment = environment ?? throw new ArgumentNullException(nameof(environment));
        _site = site ?? throw new ArgumentNullException(nameof(site));
        _logger = logger ?? throw new ArgumentNullException(nameof(logger));

        BaseUrl = _environment.BaseUrl.TrimEnd('/');

        _settings = settings ?? new RunSettings();
        _injected = handler;
        _handler = handler ?? new HttpClientHandler
        {
            CookieContainer = _cookies,
            UseCookies = true,
            UseDefaultCredentials = false,
            AutomaticDecompression = DecompressionMethods.GZip | DecompressionMethods.Deflate,
        };

        _client = new HttpClient(_handler)
        {
            BaseAddress = new Uri(BaseUrl),
            Timeout = TimeSpan.FromSeconds(_settings.HttpTimeoutSeconds),
        };
    }

    /// <summary>Address of the Creatio instance, without a trailing slash.</summary>
    public string BaseUrl { get; }

    /// <summary>
    /// The client that signs in as the named configured user: one per user, created on first use and signed in
    /// once, with its own cookies. Disposed with this client.
    /// </summary>
    /// <param name="username">A configured user.</param>
    public CreatioODataClient ForUser(string username)
    {
        lock (_byUser)
        {
            if (!_byUser.TryGetValue(username, out var client))
            {
                _byUser[username] = client = new CreatioODataClient(_environment, _site, _logger, _injected, _settings) { _username = username };
            }

            return client;
        }
    }

    /// <summary>
    /// Signs in, once per client. Creatio answers 200 even for a rejected login, so the verdict is
    /// taken from the body rather than the status code.
    /// </summary>
    /// <param name="username">User to sign in as, or null for this client's user (<see cref="ForUser"/>), else the first configured one.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    /// <exception cref="InvalidOperationException">The user is unknown, or Creatio refused the login.</exception>
    public async Task AuthenticateAsync(string? username = null, CancellationToken cancellationToken = default)
    {
        if (_authenticated)
        {
            return;
        }

        username ??= _username;
        var credentials = username is null
            ? _environment.Users.FirstOrDefault()
            : _environment.Users.FirstOrDefault(
                u => string.Equals(u.Username, username, StringComparison.OrdinalIgnoreCase));

        if (credentials is null)
        {
            throw new InvalidOperationException(
                "User '" + (username ?? "(first configured)") + "' is not in the environment configuration.");
        }

        var payload = JsonSerializer.Serialize(new
        {
            UserName = credentials.Username,
            UserPassword = credentials.Password,
        });

        using var content = new StringContent(payload, System.Text.Encoding.UTF8, "application/json");
        using var response = await _client
            .PostAsync(BuildAuthUri(), content, cancellationToken)
            .ConfigureAwait(false);

        response.EnsureSuccessStatusCode();

        // A handler without a cookie container still sees the header; the CSRF value is what every write echoes.
        if (response.Headers.TryGetValues("Set-Cookie", out var setCookies))
        {
            _csrf = setCookies.Select(c => c.Split(';')[0]).Where(c => c.StartsWith("BPMCSRF=", StringComparison.Ordinal))
                .Select(c => c["BPMCSRF=".Length..]).LastOrDefault() ?? _csrf;
        }

        var body = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
        using var parsed = JsonDocument.Parse(body);

        if (!parsed.RootElement.TryGetProperty("Code", out var code) || code.GetInt32() != 0)
        {
            var message = parsed.RootElement.TryGetProperty("Message", out var m) ? m.GetString() : body;
            throw new InvalidOperationException("Creatio refused the login: " + message);
        }

        _authenticated = true;
        _logger.LogDebug("Authenticated {User} for OData.", credentials.Username);
    }

    /// <summary>
    /// Reads an OData collection and returns the rows as parsed JSON.
    /// </summary>
    /// <param name="entity">Entity set, for example <c>SysSchema</c>.</param>
    /// <param name="select">Columns to return; all of them when null.</param>
    /// <param name="filter">OData filter expression, applied server side.</param>
    /// <param name="top">Maximum rows to return.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    /// <exception cref="InvalidOperationException">The request failed, or the response was not OData.</exception>
    public async Task<IReadOnlyList<JsonElement>> QueryAsync(
        string entity,
        IEnumerable<string>? select = null,
        string? filter = null,
        int? top = null,
        CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);

        var query = new List<string>();
        if (select is not null)
        {
            query.Add("$select=" + string.Join(",", select));
        }

        if (filter is not null)
        {
            query.Add("$filter=" + HttpUtility.UrlEncode(filter));
        }

        if (top is not null)
        {
            query.Add("$top=" + top.Value.ToString(System.Globalization.CultureInfo.InvariantCulture));
        }

        var path = (_site.ODataBasePath ?? "/0/odata").TrimEnd('/') + "/" + entity;
        if (query.Count > 0)
        {
            path += "?" + string.Join("&", query);
        }

        using var request = new HttpRequestMessage(HttpMethod.Get, BaseUrl + path);
        request.Headers.Add("Accept", "application/json");

        using var response = await _client.SendAsync(request, cancellationToken).ConfigureAwait(false);

        if (!response.IsSuccessStatusCode)
        {
            var error = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
            throw new InvalidOperationException(
                "OData request for '" + entity + "' failed with " + (int)response.StatusCode + ": " +
                error[..Math.Min(error.Length, 400)]);
        }

        var body = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);
        using var document = JsonDocument.Parse(body);

        if (!document.RootElement.TryGetProperty("value", out var rows))
        {
            throw new InvalidOperationException("OData response for '" + entity + "' had no value array.");
        }

        return rows.EnumerateArray().Select(r => r.Clone()).ToArray();
    }

    /// <summary>
    /// Starts a process through <c>ProcessEngineService.svc/RunProcess</c> and returns what the
    /// engine answered, result parameters included. The CSRF cookie Creatio sets at login is echoed
    /// as a header, which is what every writing call needs.
    /// </summary>
    /// <param name="schemaName">Schema name of the process.</param>
    /// <param name="parameters">Values to pass in, as text; the engine converts them.</param>
    /// <param name="resultParameters">Codes of the parameters to read back.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task<ProcessRunResult> RunProcessAsync(
        string schemaName,
        IReadOnlyDictionary<string, string> parameters,
        IEnumerable<string> resultParameters,
        CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);

        var payload = JsonSerializer.Serialize(new
        {
            schemaName,
            parameterValues = parameters.Select(p => new { name = p.Key, value = p.Value }).ToArray(),
            resultParameterNames = resultParameters.ToArray(),
        });

        var path = (_site.ProcessStartPath ?? "/0/ServiceModel/ProcessEngineService.svc/RunProcess").Trim();
        var body = await SendAsync(HttpMethod.Post, path.StartsWith('/') ? path : "/" + path, payload, "RunProcess '" + schemaName + "'", cancellationToken)
            .ConfigureAwait(false);

        _logger.LogDebug("RunProcess {Process}: {Body}", schemaName, body[..Math.Min(body.Length, 400)]);
        return ProcessRunResult.Parse(schemaName, body);
    }

    /// <summary>Cancels process runs: <c>ProcessEngineService.svc/CancelExecution</c> with the ids joined by ';', the call of the Process Log's cancel.</summary>
    /// <param name="runIds">The <c>SysProcessLog</c> ids of the runs.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task CancelExecutionAsync(IReadOnlyList<string> runIds, CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
        var payload = JsonSerializer.Serialize(new { processDataIds = string.Join(";", runIds) });
        await SendAsync(HttpMethod.Post, "/0/ServiceModel/ProcessEngineService.svc/CancelExecution", payload, "CancelExecution of " + runIds.Count + " run(s)", cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>
    /// Inserts a record and returns its <c>Id</c>. The body is typed by <see cref="Execution.ODataValues"/>,
    /// as the filters of the checks are, so a value is written the way it is later compared.
    /// </summary>
    /// <param name="entity">Entity set, for example <c>UsrOrder</c>.</param>
    /// <param name="values">Column values as JSON-ready objects, keyed by the OData column name.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task<Guid> InsertAsync(string entity, IReadOnlyDictionary<string, object?> values, CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
        var body = await SendAsync(HttpMethod.Post, EntityPath(entity), JsonSerializer.Serialize(values), "insert into '" + entity + "'", cancellationToken)
            .ConfigureAwait(false);

        using var document = JsonDocument.Parse(body);
        return document.RootElement.TryGetProperty("Id", out var id) && id.TryGetGuid(out var guid)
            ? guid
            : throw new InvalidOperationException("insert into '" + entity + "' answered without an Id: " + body[..Math.Min(body.Length, 400)]);
    }

    /// <summary>Changes columns of one record (<c>PATCH</c>); a PATCH of an id nobody has yet creates the record (an upsert).</summary>
    /// <param name="entity">Entity set.</param>
    /// <param name="id">The record.</param>
    /// <param name="values">Column values keyed by the OData column name.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    /// <returns><see langword="true"/> when the record did not exist before, so the PATCH created it.</returns>
    public async Task<bool> UpdateAsync(string entity, Guid id, IReadOnlyDictionary<string, object?> values, CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
        var existed = (await QueryAsync(entity, new[] { "Id" }, "Id eq " + id, 1, cancellationToken).ConfigureAwait(false)).Count > 0;
        await SendAsync(HttpMethod.Patch, EntityPath(entity) + "(" + id + ")", JsonSerializer.Serialize(values), "update of '" + entity + "' " + id, cancellationToken)
            .ConfigureAwait(false);
        return !existed;
    }

    /// <summary>Writes the content of a file record (<c>PUT &lt;entity&gt;(id)/Data</c>, octet stream); the platform sets <c>Size</c> and the storage.</summary>
    /// <param name="entity">Entity set of a file object, for example <c>UsrOrderFile</c>.</param>
    /// <param name="id">The record.</param>
    /// <param name="content">The bytes of the file.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task PutDataAsync(string entity, Guid id, byte[] content, CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
        var body = new ByteArrayContent(content);
        body.Headers.ContentType = new System.Net.Http.Headers.MediaTypeHeaderValue("application/octet-stream");
        await SendContentAsync(HttpMethod.Put, EntityPath(entity) + "(" + id + ")/Data", body, "upload of the content of '" + entity + "' " + id, cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>Deletes one record.</summary>
    /// <param name="entity">Entity set.</param>
    /// <param name="id">The record.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task DeleteAsync(string entity, Guid id, CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
        await SendAsync(HttpMethod.Delete, EntityPath(entity) + "(" + id + ")", null, "delete of '" + entity + "' " + id, cancellationToken)
            .ConfigureAwait(false);
    }

    /// <summary>
    /// Counts the records matching a filter: <c>/$count</c>, and <c>$count=true</c> with <c>@odata.count</c>
    /// when a version refuses the bare segment.
    /// </summary>
    /// <param name="entity">Entity set.</param>
    /// <param name="filter">OData filter expression, or null for every record.</param>
    /// <param name="cancellationToken">Cancels the request.</param>
    public async Task<long> CountAsync(string entity, string? filter, CancellationToken cancellationToken = default)
    {
        await AuthenticateAsync(cancellationToken: cancellationToken).ConfigureAwait(false);
        var encoded = filter is null ? null : HttpUtility.UrlEncode(filter);

        try
        {
            var bare = await SendAsync(HttpMethod.Get, EntityPath(entity) + "/$count" + (encoded is null ? string.Empty : "?$filter=" + encoded),
                null, "count of '" + entity + "'", cancellationToken).ConfigureAwait(false);
            if (long.TryParse(bare.Trim().Trim('\uFEFF'), System.Globalization.NumberStyles.Integer, System.Globalization.CultureInfo.InvariantCulture, out var count))
            {
                return count;
            }
        }
        catch (InvalidOperationException ex)
        {
            _logger.LogDebug("Bare $count of {Entity} refused ({Message}); asking for @odata.count.", entity, ex.Message);
        }

        var body = await SendAsync(HttpMethod.Get, EntityPath(entity) + "?$count=true&$top=0" + (encoded is null ? string.Empty : "&$filter=" + encoded),
            null, "count of '" + entity + "'", cancellationToken).ConfigureAwait(false);
        using var document = JsonDocument.Parse(body);
        return document.RootElement.TryGetProperty("@odata.count", out var counted)
            ? counted.GetInt64()
            : throw new InvalidOperationException("count of '" + entity + "' answered without @odata.count.");
    }

    private string EntityPath(string entity) => (_site.ODataBasePath ?? "/0/odata").TrimEnd('/') + "/" + entity;

    /// <summary>
    /// One request: JSON in and out, the CSRF value echoed and <c>ForceUseSession</c> set, which cookie-based
    /// OData writes need. A non-2xx answer throws with the first 400 characters of the body - what Creatio says
    /// about a refused write.
    /// </summary>
    private Task<string> SendAsync(HttpMethod method, string path, string? json, string what, CancellationToken cancellationToken) =>
        SendContentAsync(method, path, json is null ? null : new StringContent(json, System.Text.Encoding.UTF8, "application/json"), what, cancellationToken);

    private async Task<string> SendContentAsync(HttpMethod method, string path, HttpContent? content, string what, CancellationToken cancellationToken)
    {
        using var request = new HttpRequestMessage(method, BaseUrl + path);
        request.Headers.Add("Accept", "application/json");
        request.Headers.Add("ForceUseSession", "true");
        request.Content = content;

        var csrf = _cookies.GetCookies(new Uri(BaseUrl))["BPMCSRF"]?.Value ?? _csrf;
        if (!string.IsNullOrEmpty(csrf))
        {
            request.Headers.Add("BPMCSRF", csrf);
        }

        using var response = await _client.SendAsync(request, cancellationToken).ConfigureAwait(false);
        var body = await response.Content.ReadAsStringAsync(cancellationToken).ConfigureAwait(false);

        if (!response.IsSuccessStatusCode)
        {
            throw new InvalidOperationException(what + " failed with " + (int)response.StatusCode + ": " + body[..Math.Min(body.Length, 400)]);
        }

        return body;
    }

    private Uri BuildAuthUri()
    {
        if (!string.IsNullOrWhiteSpace(_environment.AuthUrl))
        {
            return new Uri(_environment.AuthUrl, UriKind.Absolute);
        }

        var path = _site.AuthPath.Trim();
        return new Uri(BaseUrl + (path.StartsWith('/') ? path : "/" + path), UriKind.Absolute);
    }

    /// <summary>Releases the underlying HTTP client.</summary>
    public void Dispose()
    {
        foreach (var client in _byUser.Values)
        {
            client.Dispose();
        }

        _client.Dispose();
        _handler.Dispose();
    }
}
