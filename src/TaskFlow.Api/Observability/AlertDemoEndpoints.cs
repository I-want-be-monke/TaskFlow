namespace TaskFlow.Api.Observability;

// Opt-in fault injection for the local alerts demonstration. No database writes.
internal static class AlertDemoEndpoints
{
    private static int runtimeDemoRunning;

    public static void MapAlertDemo(this WebApplication app)
    {
        if (!app.Configuration.GetValue<bool>("AlertDemo:Enabled"))
        {
            return;
        }

        app.MapGet("/internal/alert-demo/runtime", async (int? seconds, CancellationToken cancellationToken) =>
        {
            int duration = seconds ?? 300;
            if (duration is < 1 or > 360)
            {
                return Results.BadRequest(new { error = "seconds must be between 1 and 360" });
            }

            if (Interlocked.CompareExchange(ref runtimeDemoRunning, 1, 0) != 0)
            {
                return Results.Conflict(new { error = "A runtime demonstration is already running" });
            }

            try
            {
                // Touch the pages so RSS reflects real resident memory, rather than
                // reserved virtual address space. Stay below the Pod's 512 MiB limit.
                byte[] retained = new byte[320 * 1024 * 1024];
                Array.Fill(retained, (byte)1);
                DateTime deadline = DateTime.UtcNow.AddSeconds(duration);
                while (DateTime.UtcNow < deadline)
                {
                    GC.Collect(2, GCCollectionMode.Forced, blocking: true, compacting: false);
                    await Task.Delay(TimeSpan.FromMilliseconds(500), cancellationToken);
                }

                GC.KeepAlive(retained);
                return Results.Ok(new { mode = "runtime", seconds = duration });
            }
            finally
            {
                Interlocked.Exchange(ref runtimeDemoRunning, 0);
            }
        }).AllowAnonymous().DisableRateLimiting().DisableRequestTimeout();
    }
}
