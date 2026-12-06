using System.Text.Json;
using CreatioAutoTests.Configuration;

namespace CreatioAutoTests.Runner;

/// <summary>
/// The site a run hits (S62-T06 row 6): <c>--env &lt;clio name&gt;</c>, else the <c>environment</c> of <c>--project &lt;project.json&gt;</c>,
/// else <c>creatio.env.config.json</c>. The address, the clio name and the login's password of the chosen source replace the config's;
/// the config's other users stay. A chosen site allows <c># dev-only</c> cases only when its project.json says <c>"mayBreak": true</c>.
/// </summary>
public static class EnvironmentSelection
{
    /// <summary>Where clio keeps its environments: <c>%LOCALAPPDATA%/creatio/clio/appsettings.json</c>.</summary>
    public static string ClioSettingsPath =>
        Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "creatio", "clio", "appsettings.json");

    /// <summary>Applies the first source given to <paramref name="environment"/>; returns what it came from, or null when the config stays.</summary>
    /// <exception cref="InvalidOperationException">The clio name is not registered, or the project.json has no environment url.</exception>
    public static string? Apply(EnvironmentConfig environment, string? clioName, string? projectPath, string? clioSettingsPath = null)
    {
        if (!string.IsNullOrWhiteSpace(clioName))
        {
            var settingsPath = clioSettingsPath ?? ClioSettingsPath;
            using var settings = JsonDocument.Parse(File.ReadAllText(settingsPath));
            if (!settings.RootElement.TryGetProperty("Environments", out var all) || !all.TryGetProperty(clioName, out var clio))
            {
                throw new InvalidOperationException("--env " + clioName + ": clio has no environment of that name (" + settingsPath + ").");
            }

            Use(environment, Text(clio, "Uri"), Text(clio, "Login"), Text(clio, "Password"), clioName, false);
            return "--env " + clioName;
        }

        if (string.IsNullOrWhiteSpace(projectPath))
        {
            return null;
        }

        using var project = JsonDocument.Parse(File.ReadAllText(projectPath));
        if (!project.RootElement.TryGetProperty("environment", out var site) || string.IsNullOrWhiteSpace(Text(site, "url")))
        {
            throw new InvalidOperationException("--project " + projectPath + " has no environment.url.");
        }

        Use(environment, Text(site, "url"), Text(site, "login"), Text(site, "password"), Text(site, "clioName"),
            site.TryGetProperty("mayBreak", out var mayBreak) && mayBreak.ValueKind == JsonValueKind.True);
        return "--project " + projectPath;
    }

    private static void Use(EnvironmentConfig environment, string url, string login, string password, string clioName, bool allowDevOnly)
    {
        environment.BaseUrl = url;
        environment.AuthUrl = null;
        environment.ClioEnvironment = clioName.Length == 0 ? null : clioName;
        environment.AllowDevOnly = allowDevOnly;
        if (login.Length == 0)
        {
            return;
        }

        var user = environment.Users.FirstOrDefault(u => string.Equals(u.Username, login, StringComparison.OrdinalIgnoreCase));
        if (user is null)
        {
            environment.Users.Insert(0, new UserCredentials { Username = login, Password = password });
            return;
        }

        user.Password = password;
    }

    private static string Text(JsonElement element, string name) =>
        element.TryGetProperty(name, out var value) && value.ValueKind == JsonValueKind.String ? value.GetString()!.Trim() : string.Empty;
}
