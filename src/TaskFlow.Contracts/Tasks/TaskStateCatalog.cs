namespace TaskFlow.Contracts.Tasks;

/// <summary>Wire values shared by task forms and API validation messages.</summary>
public static class TaskStateCatalog
{
    public const string DefaultStatus = "Todo";
    public const string DefaultPriority = "Medium";

    public static IReadOnlyList<string> Statuses { get; } =
        Array.AsReadOnly<string>([DefaultStatus, "InProgress", "Done"]);

    public static IReadOnlyList<string> Priorities { get; } =
        Array.AsReadOnly<string>(["Low", DefaultPriority, "High"]);

    public static string StatusValidationMessage { get; } =
        $"Status must be one of: {string.Join(", ", Statuses)}.";

    public static string PriorityValidationMessage { get; } =
        $"Priority must be one of: {string.Join(", ", Priorities)}.";
}
