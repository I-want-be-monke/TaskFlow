using System.ComponentModel.DataAnnotations;

namespace TaskFlow.Api.Configuration;

public sealed class AuthOptions
{
    public const string SectionName = "Auth";

    public bool AllowRegistration { get; init; } = true;

    [Range(1, 100)]
    public int MaxFailedAccessAttempts { get; init; } = 5;

    [Range(1, 1440)]
    public int LockoutMinutes { get; init; } = 15;

    [Range(1, 10080)]
    public int CookieLifetimeMinutes { get; init; } = 480;
}
