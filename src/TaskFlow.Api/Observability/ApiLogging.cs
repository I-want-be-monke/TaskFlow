using TaskFlow.Infrastructure.Observability;

namespace TaskFlow.Api.Observability;

internal static class ApiLogging
{
    public static void ConfigureApiLogging(this WebApplicationBuilder builder)
    {
        string configuredServiceVersion = builder.Configuration["Observability:ServiceVersion"] ?? "dev";
        string loggingServiceVersion = string.IsNullOrWhiteSpace(configuredServiceVersion)
            ? "invalid"
            : configuredServiceVersion;

        builder.Logging.ClearProviders();
        builder.Logging.AddTaskFlowJsonConsole(
            serviceName: "TaskFlow.Api",
            serviceVersion: loggingServiceVersion,
            deploymentEnvironment: builder.Environment.EnvironmentName,
            instanceId: builder.Configuration["Observability:InstanceId"]);
        builder.Logging.AddFilter("Microsoft.AspNetCore.Hosting.Diagnostics", LogLevel.Warning);
        builder.Logging.AddFilter("Microsoft.AspNetCore.Diagnostics.ExceptionHandlerMiddleware", LogLevel.None);
        builder.Logging.AddFilter("Microsoft.EntityFrameworkCore.Database.Command", LogLevel.Warning);
        builder.Logging.AddFilter("Microsoft.EntityFrameworkCore.Database.Connection", LogLevel.Warning);
    }

    public static void RegisterLifecycleLogging(this WebApplication app)
    {
        ILogger lifecycleLogger = app.Services.GetRequiredService<ILoggerFactory>().CreateLogger("TaskFlow.Lifecycle");
        app.Lifetime.ApplicationStarted.Register(() => lifecycleLogger.LogInformation(
            TaskFlowLogEvents.ApplicationStarted,
            "Application started. ProcessType={process_type}",
            "api"));
        app.Lifetime.ApplicationStopping.Register(() => lifecycleLogger.LogInformation(
            TaskFlowLogEvents.ApplicationStopping,
            "Application stopping. ProcessType={process_type}",
            "api"));
        app.Lifetime.ApplicationStopped.Register(() => lifecycleLogger.LogInformation(
            TaskFlowLogEvents.ApplicationStopped,
            "Application stopped. ProcessType={process_type}",
            "api"));
    }
}
