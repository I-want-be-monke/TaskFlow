using Microsoft.AspNetCore.Diagnostics.HealthChecks;

namespace TaskFlow.Api.Health;

internal static class HealthEndpoints
{
    public static void MapTaskFlowHealthChecks(this WebApplication app)
    {
        app.MapHealthChecks("/health/live", new HealthCheckOptions
            {
                Predicate = _ => false,
            })
            .AllowAnonymous()
            .DisableRateLimiting();

        app.MapHealthChecks("/health/ready", new HealthCheckOptions
            {
                Predicate = registration => registration.Tags.Contains("ready"),
            })
            .DisableRateLimiting();

        // Internal ClusterIP endpoint: a status only, without database details.
        // Keep readiness independent of optional release-demonstration routes.
        app.MapHealthChecks("/health/kubernetes-ready", new HealthCheckOptions
            {
                Predicate = registration => registration.Tags.Contains("ready"),
            })
            .AllowAnonymous()
            .DisableRateLimiting();
    }
}
