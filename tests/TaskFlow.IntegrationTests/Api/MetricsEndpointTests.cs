using Microsoft.Extensions.Logging.Abstractions;
using TaskFlow.Api.Observability;

namespace TaskFlow.IntegrationTests.Api;

public sealed class MetricsEndpointTests
{
    [Fact]
    public async Task AlertRuntimeDemo_IsDisabledByDefault()
    {
        await using var factory = new TaskFlowWebApplicationFactory(
            "Host=127.0.0.1;Database=unused;Username=unused;Password=unused");
        using HttpClient client = factory.CreateHttpsClient();

        using HttpResponseMessage response = await client.GetAsync(
            "/internal/alert-demo/runtime?seconds=1", TestContext.Current.CancellationToken);

        Assert.Equal(System.Net.HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Theory]
    [InlineData(0)]
    [InlineData(361)]
    public async Task AlertRuntimeDemo_RejectsUnboundedDuration(int seconds)
    {
        await using var factory = new TaskFlowWebApplicationFactory(
            "Host=127.0.0.1;Database=unused;Username=unused;Password=unused",
            new Dictionary<string, string?> { ["AlertDemo:Enabled"] = "true" });
        using HttpClient client = factory.CreateHttpsClient();

        using HttpResponseMessage response = await client.GetAsync(
            $"/internal/alert-demo/runtime?seconds={seconds}", TestContext.Current.CancellationToken);

        Assert.Equal(System.Net.HttpStatusCode.BadRequest, response.StatusCode);
    }

    [Fact]
    public async Task SloDemoRoute_IsDisabledByDefault()
    {
        await using var factory = new TaskFlowWebApplicationFactory(
            "Host=127.0.0.1;Database=unused;Username=unused;Password=unused");
        using HttpClient client = factory.CreateHttpsClient();

        using HttpResponseMessage response = await client.GetAsync(
            "/internal/slo-demo", TestContext.Current.CancellationToken);

        Assert.Equal(System.Net.HttpStatusCode.Unauthorized, response.StatusCode);
    }

    [Fact]
    public async Task SloDemoRoute_EmitsSuccessAndFailureForHttpMetrics()
    {
        await using var factory = new TaskFlowWebApplicationFactory(
            "Host=127.0.0.1;Database=unused;Username=unused;Password=unused",
            new Dictionary<string, string?> { ["SloDemo:Enabled"] = "true" });
        using HttpClient client = factory.CreateHttpsClient();

        using HttpResponseMessage ok = await client.GetAsync(
            "/internal/slo-demo?mode=ok", TestContext.Current.CancellationToken);
        using HttpResponseMessage fail = await client.GetAsync(
            "/internal/slo-demo?mode=fail", TestContext.Current.CancellationToken);
        using HttpResponseMessage slow = await client.GetAsync(
            "/internal/slo-demo?mode=slow", TestContext.Current.CancellationToken);
        using HttpResponseMessage metricsResponse = await client.GetAsync(
            "/metrics", TestContext.Current.CancellationToken);
        string metrics = await metricsResponse.Content.ReadAsStringAsync(TestContext.Current.CancellationToken);

        Assert.Equal(System.Net.HttpStatusCode.OK, ok.StatusCode);
        Assert.Equal(System.Net.HttpStatusCode.ServiceUnavailable, fail.StatusCode);
        Assert.Equal(System.Net.HttpStatusCode.OK, slow.StatusCode);
        Assert.Contains("http_requests_received_total", metrics, StringComparison.Ordinal);
        Assert.Contains("code=\"503\"", metrics, StringComparison.Ordinal);
        Assert.Contains("http_request_duration_seconds_bucket", metrics, StringComparison.Ordinal);
        Assert.Contains("le=\"0.512\"", metrics, StringComparison.Ordinal);
    }

    [Fact]
    public async Task AnonymousEndpoint_ExportsRuntimeHttpAndFourBusinessCounters()
    {
        await using var factory = new TaskFlowWebApplicationFactory(
            "Host=127.0.0.1;Database=unused;Username=unused;Password=unused");
        using HttpClient client = factory.CreateHttpsClient();

        var events = new ApplicationEventLogger(NullLogger<ApplicationEventLogger>.Instance);
        events.ProjectCreated(Guid.NewGuid());
        events.ProjectArchived(Guid.NewGuid());
        events.TaskCreated(Guid.NewGuid(), Guid.NewGuid());
        events.TaskUpdated(Guid.NewGuid());

        using HttpResponseMessage response = await client.GetAsync("/metrics", TestContext.Current.CancellationToken);
        Assert.True(response.IsSuccessStatusCode);
        string metrics = await response.Content.ReadAsStringAsync(TestContext.Current.CancellationToken);

        Assert.Contains("taskflow_projects_created_total", metrics, StringComparison.Ordinal);
        Assert.Contains("taskflow_projects_archived_total", metrics, StringComparison.Ordinal);
        Assert.Contains("taskflow_tasks_created_total", metrics, StringComparison.Ordinal);
        Assert.Contains("taskflow_tasks_updated_total", metrics, StringComparison.Ordinal);
        Assert.Contains("process_cpu_seconds_total", metrics, StringComparison.Ordinal);
        Assert.Contains("process_working_set_bytes", metrics, StringComparison.Ordinal);
        Assert.Contains("dotnet_collection_count_total", metrics, StringComparison.Ordinal);
        Assert.Contains("http_requests_in_progress", metrics, StringComparison.Ordinal);
    }
}
