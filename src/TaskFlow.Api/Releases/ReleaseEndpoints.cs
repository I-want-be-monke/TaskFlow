using System.Reflection;

namespace TaskFlow.Api.Releases;

internal static class ReleaseEndpoints
{
    public static string Version { get; } = typeof(ReleaseEndpoints).Assembly
        .GetCustomAttributes<AssemblyMetadataAttribute>()
        .Single(metadata => metadata.Key == "TaskFlowRelease").Value!;

#if TASKFLOW_RELEASE_V2
    private static readonly string[] Capabilities = ["release-details"];
#endif

    public static void MapReleaseEndpoints(this WebApplication app)
    {
        string pod = app.Configuration["Observability:InstanceId"] ?? Environment.MachineName;
        string track = app.Configuration["ReleaseDemo:Track"] ?? "primary";
        ILogger logger = app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("TaskFlow.Release");

        app.Use(async (context, next) =>
        {
            if (context.Request.Path.StartsWithSegments("/api"))
            {
                context.Response.Headers["X-TaskFlow-Version"] = Version;
                context.Response.Headers["X-TaskFlow-Pod"] = pod;
            }

            await next(context);
        });

        app.MapGet("/api/v1/release", (HttpContext context, Guid? probe) =>
        {
            context.Response.Headers.CacheControl = "no-store";
            if (probe.HasValue)
            {
                logger.LogInformation("Release probe {release_probe_id} handled on {release_track}", probe, track);
            }

#if TASKFLOW_RELEASE_V2
            return Results.Ok(new { version = Version, pod, track, capabilities = Capabilities });
#else
            return Results.Ok(new { version = Version, pod, track });
#endif
        }).AllowAnonymous().DisableRateLimiting();
    }
}
