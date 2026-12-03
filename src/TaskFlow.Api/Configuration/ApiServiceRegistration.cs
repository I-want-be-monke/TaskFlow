using Microsoft.AspNetCore.DataProtection;
using Microsoft.AspNetCore.Mvc;
using Microsoft.AspNetCore.RateLimiting;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Diagnostics.HealthChecks;
using Microsoft.Extensions.Options;
using TaskFlow.Api.Auth;
using TaskFlow.Api.Errors;
using TaskFlow.Api.Health;
using TaskFlow.Api.Observability;
using TaskFlow.Api.RateLimiting;
using TaskFlow.Api.Security;
using TaskFlow.Application.Common.Abstractions;
using TaskFlow.Application.Projects.ArchiveProject;
using TaskFlow.Application.Projects.CreateProject;
using TaskFlow.Application.Projects.DeleteProject;
using TaskFlow.Application.Projects.GetProject;
using TaskFlow.Application.Projects.ListProjects;
using TaskFlow.Application.Projects.RestoreProject;
using TaskFlow.Application.Projects.UpdateProject;
using TaskFlow.Application.Tags.CreateTag;
using TaskFlow.Application.Tags.DeleteTag;
using TaskFlow.Application.Tags.GetTag;
using TaskFlow.Application.Tags.ListTags;
using TaskFlow.Application.Tags.UpdateTag;
using TaskFlow.Application.Tasks.AddTagToTask;
using TaskFlow.Application.Tasks.CreateTask;
using TaskFlow.Application.Tasks.DeleteTask;
using TaskFlow.Application.Tasks.GetTask;
using TaskFlow.Application.Tasks.ListTasks;
using TaskFlow.Application.Tasks.RemoveTagFromTask;
using TaskFlow.Application.Tasks.UpdateTask;
using TaskFlow.Infrastructure.Persistence;
using TaskFlow.Infrastructure.Persistence.Interceptors;
using TaskFlow.Infrastructure.Persistence.Queries;
using TaskFlow.Infrastructure.Persistence.Transactions;
using TaskFlow.Infrastructure.Repositories;

namespace TaskFlow.Api.Configuration;

internal static class ApiServiceRegistration
{
    public static void AddApiServices(this IServiceCollection services, IConfiguration configuration)
    {
        services.AddValidatedTaskFlowOptions(configuration);
        services.AddSingleton<IConfigureOptions<Microsoft.AspNetCore.Builder.ForwardedHeadersOptions>, ForwardedHeadersOptionsSetup>();
        services.AddSingleton<IConfigureOptions<Microsoft.AspNetCore.Cors.Infrastructure.CorsOptions>, CorsOptionsSetup>();
        services.AddSingleton<IConfigureOptions<Microsoft.AspNetCore.Http.Timeouts.RequestTimeoutOptions>, RequestTimeoutOptionsSetup>();
        services.AddSingleton<IConfigureOptions<Microsoft.AspNetCore.Server.Kestrel.Core.KestrelServerOptions>, KestrelRequestLimitOptionsSetup>();
        services.AddSingleton<IConfigureOptions<RateLimiterOptions>, RateLimiterOptionsSetup>();

        services.AddCors();
        services.AddRequestTimeouts();
        services.AddRateLimiter();
        services.AddHealthChecks()
            .AddCheck<PostgresReadinessHealthCheck>(
                "postgres",
                failureStatus: HealthStatus.Unhealthy,
                tags: ["ready"]);

        services.AddProblemDetails();
        services.AddExceptionHandler<GlobalExceptionHandler>();
        services.AddControllers(options => options.Filters.AddService<ApiAntiforgeryFilter>())
            .ConfigureApiBehaviorOptions(options =>
                options.InvalidModelStateResponseFactory = CreateInvalidModelStateResponse);

        services.AddHttpContextAccessor();
        services.AddScoped<ApiAntiforgeryFilter>();
        services.AddScoped<ICurrentActor, HttpContextCurrentActor>();
        services.AddSingleton<SecurityEventLogger>();
        services.AddSingleton<ApplicationEventLogger>();
        services.AddSingleton(TimeProvider.System);

        AddPersistence(services);
        services.AddApiAuthentication();
        AddRepositories(services);
        AddHandlers(services);
    }

    private static BadRequestObjectResult CreateInvalidModelStateResponse(ActionContext context)
    {
        var problem = new ValidationProblemDetails(context.ModelState)
        {
            Status = StatusCodes.Status400BadRequest,
            Title = "Bad Request",
            Detail = "The request body or parameters are invalid.",
            Type = "about:blank",
        };
        problem.Extensions["code"] = "http.invalid_request";
        problem.Extensions["traceId"] = context.HttpContext.TraceIdentifier;
        var result = new BadRequestObjectResult(problem);
        result.ContentTypes.Add("application/problem+json");
        return result;
    }

    private static void AddPersistence(IServiceCollection services)
    {
        services.AddSingleton(sp => new SlowDatabaseCommandInterceptor(
            sp.GetRequiredService<ILogger<SlowDatabaseCommandInterceptor>>(),
            sp.GetRequiredService<IOptions<ObservabilityOptions>>().Value.SlowDbThresholdMs));

        services.AddDbContext<TaskFlowDbContext>((serviceProvider, options) =>
        {
            string postgresConnectionString = serviceProvider
                .GetRequiredService<IOptions<ConnectionStringsOptions>>()
                .Value
                .Postgres;
            options.UseNpgsql(postgresConnectionString);
            options.EnableSensitiveDataLogging(false);
            options.AddInterceptors(serviceProvider.GetRequiredService<SlowDatabaseCommandInterceptor>());
        });

        services
            .AddDataProtection()
            .SetApplicationName("TaskFlow")
            .PersistKeysToDbContext<TaskFlowDbContext>();
    }

    private static void AddRepositories(IServiceCollection services)
    {
        services.AddScoped<IProjectRepository, ProjectRepository>();
        services.AddScoped<ITaskRepository, TaskRepository>();
        services.AddScoped<ITagRepository, TagRepository>();
        services.AddScoped<IProjectQueries, ProjectQueries>();
        services.AddScoped<ITaskQueries, TaskQueries>();
        services.AddScoped<ITagQueries, TagQueries>();
        services.AddScoped<IUnitOfWork, UnitOfWork>();
        services.AddScoped<ITransactionManager, EfTransactionManager>();
    }

    private static void AddHandlers(IServiceCollection services)
    {
        services.AddScoped<CreateProjectHandler>();
        services.AddScoped<GetProjectHandler>();
        services.AddScoped<ListProjectsHandler>();
        services.AddScoped<UpdateProjectHandler>();
        services.AddScoped<ArchiveProjectHandler>();
        services.AddScoped<RestoreProjectHandler>();
        services.AddScoped<DeleteProjectHandler>();

        services.AddScoped<CreateTaskHandler>();
        services.AddScoped<GetTaskHandler>();
        services.AddScoped<ListTasksHandler>();
        services.AddScoped<UpdateTaskHandler>();
        services.AddScoped<DeleteTaskHandler>();
        services.AddScoped<AddTagToTaskHandler>();
        services.AddScoped<RemoveTagFromTaskHandler>();

        services.AddScoped<CreateTagHandler>();
        services.AddScoped<GetTagHandler>();
        services.AddScoped<ListTagsHandler>();
        services.AddScoped<UpdateTagHandler>();
        services.AddScoped<DeleteTagHandler>();
    }
}
