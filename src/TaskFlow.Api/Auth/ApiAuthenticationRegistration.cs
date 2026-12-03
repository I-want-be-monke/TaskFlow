using Microsoft.AspNetCore.Authentication.Cookies;
using Microsoft.AspNetCore.Authorization;
using Microsoft.AspNetCore.Identity;
using Microsoft.Extensions.Options;
using TaskFlow.Api.Configuration;
using TaskFlow.Api.Observability;
using TaskFlow.Api.Security;
using TaskFlow.Application.Common.Errors;
using TaskFlow.Contracts.Auth;
using TaskFlow.Infrastructure.Identity;
using TaskFlow.Infrastructure.Persistence;

namespace TaskFlow.Api.Auth;

internal static class ApiAuthenticationRegistration
{
    public static void AddApiAuthentication(this IServiceCollection services)
    {
        services
            .AddIdentityCore<ApplicationUser>(options =>
            {
                options.Password.RequiredLength = PasswordPolicyRules.RequiredLength;
                options.Password.RequiredUniqueChars = PasswordPolicyRules.RequiredUniqueChars;
                options.Password.RequireDigit = true;
                options.Password.RequireLowercase = true;
                options.Password.RequireUppercase = true;
                options.Password.RequireNonAlphanumeric = true;

                options.Lockout.AllowedForNewUsers = true;
                options.User.RequireUniqueEmail = false;
            })
            .AddSignInManager()
            .AddEntityFrameworkStores<TaskFlowDbContext>();

        services.AddOptions<IdentityOptions>()
            .Configure<IOptions<AuthOptions>>((options, auth) =>
            {
                options.Lockout.MaxFailedAccessAttempts = auth.Value.MaxFailedAccessAttempts;
                options.Lockout.DefaultLockoutTimeSpan = TimeSpan.FromMinutes(auth.Value.LockoutMinutes);
            });

        services
            .AddAuthentication(options =>
            {
                options.DefaultAuthenticateScheme = IdentityConstants.ApplicationScheme;
                options.DefaultChallengeScheme = IdentityConstants.ApplicationScheme;
                options.DefaultSignInScheme = IdentityConstants.ExternalScheme;
            })
            .AddIdentityCookies();

        services.ConfigureApplicationCookie(options =>
        {
            options.Cookie.Name = "__Host-TaskFlow.Auth";
            options.Cookie.HttpOnly = true;
            options.Cookie.SecurePolicy = CookieSecurePolicy.Always;
            options.Cookie.SameSite = SameSiteMode.Strict;
            options.Cookie.Path = "/";
            options.SlidingExpiration = true;
            // Keep Identity's OnValidatePrincipal security-stamp validator installed by AddIdentityCookies.
            options.Events.OnRedirectToLogin = context =>
            {
                context.HttpContext.RequestServices
                    .GetRequiredService<SecurityEventLogger>()
                    .AuthorizationDenied(context.HttpContext, "authentication_required");
                return AuthenticationProblemWriter.WriteAsync(
                    context.HttpContext,
                    new Error(
                        new ErrorCode("auth.authentication_required"),
                        ErrorType.Unauthenticated,
                        "Authentication is required."));
            };
            options.Events.OnRedirectToAccessDenied = context =>
            {
                context.HttpContext.RequestServices
                    .GetRequiredService<SecurityEventLogger>()
                    .AuthorizationDenied(context.HttpContext, "access_forbidden");
                return AuthenticationProblemWriter.WriteAsync(
                    context.HttpContext,
                    new Error(
                        new ErrorCode("auth.forbidden"),
                        ErrorType.Forbidden,
                        "Access is forbidden."));
            };
        });

        services.AddOptions<CookieAuthenticationOptions>(IdentityConstants.ApplicationScheme)
            .Configure<IOptions<AuthOptions>>((options, auth) =>
                options.ExpireTimeSpan = TimeSpan.FromMinutes(auth.Value.CookieLifetimeMinutes));

        services.AddAntiforgery(options =>
        {
            options.HeaderName = "X-XSRF-TOKEN";
            options.Cookie.Name = "__Host-TaskFlow.Antiforgery";
            options.Cookie.HttpOnly = true;
            options.Cookie.SecurePolicy = CookieSecurePolicy.Always;
            options.Cookie.SameSite = SameSiteMode.Strict;
            options.Cookie.Path = "/";
        });

        services.AddAuthorizationBuilder()
            .SetFallbackPolicy(new AuthorizationPolicyBuilder()
                .RequireAuthenticatedUser()
                .Build());
    }
}
