using System.Reflection;
using CreatioAutoTests.Commands;
using CreatioAutoTests.Configuration;
using CreatioAutoTests.Execution;
using CreatioAutoTests.Frontend;
using CreatioAutoTests.Frontend.Fields;
using CreatioAutoTests.Tests.Support;
using CreatioAutoTests.Validation;
using Microsoft.Extensions.DependencyInjection;
using Microsoft.Extensions.Logging.Abstractions;
using Microsoft.Playwright;

namespace CreatioAutoTests.Tests;

[TestFixture]
public sealed class LookupStateTests
{
    [TestCase(null, null, false, false)]
    [TestCase("aria-readonly", "false", false, false)]
    [TestCase("readonly", "", false, true)]
    [TestCase("aria-readonly", "true", false, true)]
    [TestCase("disabled", "", false, true)]
    [TestCase(null, null, true, true)]
    public async Task Lookup_state_checks_validate_and_run(string? attribute, string? value, bool disabled, bool readOnly)
    {
        var lookup = CreateLookup(attribute, value, disabled);
        await RunCheck(lookup, readOnly ? "not editable" : "editable");
        await RunCheck(lookup, readOnly ? "readonly" : "not readonly");
        Assert.ThrowsAsync<CommandFailedException>(() => RunCheck(lookup, readOnly ? "editable" : "not editable"));
        Assert.ThrowsAsync<CommandFailedException>(() => RunCheck(lookup, readOnly ? "not readonly" : "readonly"));
    }

    [Test]
    public void A_lookup_without_an_input_cannot_pass_the_editable_check()
    {
        var lookup = CreateLookup(null, null, false, inputCount: 0);
        Assert.ThrowsAsync<CommandFailedException>(() => RunCheck(lookup, "editable"));
    }

    private static readonly ElementDefinition Definition = CatalogBuilder.Element("UsrStatus", "Lookup", "UsrOrderPage");

    private static async Task RunCheck(LookupField lookup, string state)
    {
        using var services = new ServiceCollection().AddSingleton<ValueCompatibilityPolicy>().BuildServiceProvider();
        var catalog = CatalogBuilder.Build(Definition);
        var commands = new ScriptParser().Parse(new[] { "use Supervisor", "open UsrOrderPage", "check UsrStatus is " + state });
        var validation = new ValidationContext(catalog, new Dictionary<string, string>(), new[] { "Supervisor" },
            new Dictionary<string, ObjectDefinition>());
        var plan = new ScriptValidator(CommandRegistry.Discover(), services).Validate("lookup", "lookup.act", commands, validation);
        Assert.That(plan.IsValid, Is.True, plan.DescribeIssues());

        await new CheckCommand().ExecuteAsync(new CommandContext(plan.Steps[^1], new IUiElement[] { lookup },
            new FakeExecutionSession { Catalog = catalog }, NullLogger.Instance));
    }

    private static LookupField CreateLookup(string? attribute, string? value, bool disabled, int inputCount = 1)
    {
        var input = Stub<ILocator>((method, args) => method switch
        {
            "CountAsync" => Task.FromResult(inputCount),
            "GetAttributeAsync" => Task.FromResult(Equals(args[0], attribute) ? value : null),
            "IsDisabledAsync" => Task.FromResult(disabled),
            _ => throw new NotSupportedException(method),
        });
        var host = Stub<ILocator>((method, args) => method switch
        {
            "Locator" when Equals(args[0], "input.mat-mdc-input-element, input.mat-input-element, input.crt-autocomplete-input, input[role=\"combobox\"]") => input,
            "GetAttributeAsync" => Task.FromResult<string?>(null),
            _ => throw new NotSupportedException(method),
        });
        var page = Stub<IPage>((method, args) =>
            method == "Locator" && Equals(args[0], "crt-combobox[element-name=\"UsrStatus\"]")
                ? host
                : throw new NotSupportedException(method));
        return new LookupField(new ElementRuntimeContext(page, Definition, new RunSettings(), NullLogger.Instance));
    }

    private static T Stub<T>(Func<string, object?[], object?> invoke) where T : class
    {
        var proxy = DispatchProxy.Create<T, LocatorStub>();
        ((LocatorStub)(object)proxy).Handle = invoke;
        return proxy;
    }

    public class LocatorStub : DispatchProxy
    {
        public Func<string, object?[], object?> Handle { get; set; } = null!;

        protected override object? Invoke(MethodInfo? targetMethod, object?[]? args) =>
            targetMethod!.Name == "get_First" ? this : Handle(targetMethod.Name, args ?? []);
    }
}
