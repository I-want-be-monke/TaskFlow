using TaskFlow.Client.Ui;
using TaskFlow.Contracts.Tasks;
using TaskFlow.Domain.Tasks;
using DomainTaskStatus = TaskFlow.Domain.Tasks.TaskStatus;

namespace TaskFlow.IntegrationTests.Client;

public sealed class TaskStateCatalogTests
{
    [Fact]
    public void StatusOptions_StayCompatibleWithDomainAndFormDefault()
    {
        Assert.Equal(Enum.GetNames<DomainTaskStatus>(), TaskStateCatalog.Statuses);
        Assert.Contains(new TaskFormModel().Status, TaskStateCatalog.Statuses);
    }

    [Fact]
    public void PriorityOptions_StayCompatibleWithDomainAndFormDefault()
    {
        Assert.Equal(Enum.GetNames<TaskPriority>(), TaskStateCatalog.Priorities);
        Assert.Contains(new TaskFormModel().Priority, TaskStateCatalog.Priorities);
    }
}
