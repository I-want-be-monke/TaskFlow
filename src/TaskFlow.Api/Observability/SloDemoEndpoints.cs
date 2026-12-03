namespace TaskFlow.Api.Observability;

internal static class SloDemoEndpoints
{
    // Only enabled for the SLO demonstration.
    public static void MapSloDemo(this WebApplication app)
    {
        if (!app.Configuration.GetValue<bool>("SloDemo:Enabled"))
        {
            return;
        }

        app.MapGet("/internal/slo-demo", async (string? mode, CancellationToken cancellationToken) =>
        {
            if (string.Equals(mode, "slow", StringComparison.OrdinalIgnoreCase))
            {
                await Task.Delay(TimeSpan.FromSeconds(1), cancellationToken);
                return Results.Ok(new { mode = "slow" });
            }

            return string.Equals(mode, "fail", StringComparison.OrdinalIgnoreCase)
                ? Results.StatusCode(StatusCodes.Status503ServiceUnavailable)
                : Results.Ok(new { mode = "ok" });
        }).AllowAnonymous().DisableRateLimiting();
    }
}
