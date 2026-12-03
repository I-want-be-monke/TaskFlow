using Microsoft.Extensions.Options;
using Prometheus;
using TaskFlow.Api.Configuration;
using TaskFlow.Api.Health;
using TaskFlow.Api.Middleware;
using TaskFlow.Api.Observability;
using TaskFlow.Api.Releases;

WebApplicationBuilder builder = WebApplication.CreateBuilder(args);

bool releaseDemo = builder.Configuration.GetValue<bool>("ReleaseDemo:Enabled");
if (releaseDemo)
{
    builder.Configuration["Observability:ServiceVersion"] = ReleaseEndpoints.Version;
}

builder.ConfigureApiLogging();
builder.Services.AddApiServices(builder.Configuration);

WebApplication app = builder.Build();
app.RegisterLifecycleLogging();
SecurityEventLogger securityEventLogger = app.Services.GetRequiredService<SecurityEventLogger>();

app.UseForwardedHeaders();
app.UseMiddleware<RequestLoggingMiddleware>();
app.UseRouting();
app.UseHttpMetrics();
app.UseExceptionHandler();
app.UseMiddleware<RequestBodyLimitMiddleware>();
app.UseRequestTimeouts();

if (app.Environment.IsDevelopment())
{
    app.UseCors(CorsOptionsSetup.DevelopmentPolicyName);
}

app.UseAuthentication();
app.UseRateLimiter();
app.UseAuthorization();

app.MapControllers();

if (releaseDemo)
{
    app.MapReleaseEndpoints();
}

// The API Service is ClusterIP and the public frontend proxies only /api/.
// vmagent can scrape this anonymous endpoint inside the cluster.
app.MapMetrics().AllowAnonymous().DisableRateLimiting();

app.MapAlertDemo();
app.MapSloDemo();
app.MapTaskFlowHealthChecks();

try
{
    app.Run();
}
catch (OptionsValidationException)
{
    securityEventLogger.ConfigurationError("options_validation_failed");
    throw;
}

public partial class Program
{
}
