using TaskFlow.Application.Common.Abstractions;
using TaskFlow.Application.Common.Results;
using TaskFlow.Application.Tasks.Common;
using TaskFlow.Domain.Tasks;

namespace TaskFlow.Application.Tasks.DeleteTask;

public sealed class DeleteTaskHandler(
    ICurrentActor currentActor,
    IProjectRepository projectRepository,
    ITaskRepository taskRepository,
    IUnitOfWork unitOfWork,
    ITransactionManager transactionManager)
{
    public async Task<Result> HandleAsync(
        DeleteTaskCommand command,
        CancellationToken cancellationToken)
    {
        Result validation = DeleteTaskValidator.Validate(command);
        if (validation.IsFailure)
        {
            return validation;
        }

        if (!currentActor.IsAuthenticated)
        {
            return Result.Failure(TaskErrors.Unauthenticated());
        }

        TaskItem? existing = await taskRepository.GetOwnedByIdAsync(
            currentActor.UserId,
            command.TaskId,
            cancellationToken);

        if (existing is null)
        {
            return Result.Failure(TaskErrors.NotFound());
        }

        return await transactionManager.ExecuteAsync(
            async transactionCancellationToken =>
            {
                Result<TaskItem> target = await TaskMutationTarget.LockAsync(
                    projectRepository,
                    taskRepository,
                    currentActor.UserId,
                    existing.ProjectId,
                    command.TaskId,
                    transactionCancellationToken);

                if (target.IsFailure)
                {
                    return Result.Failure(target.Error!);
                }

                TaskItem task = target.Value;

                if (task.Version != command.Version)
                {
                    return Result.Failure(TaskErrors.VersionConflict(command.Version, task.Version));
                }

                taskRepository.Remove(task);
                return await unitOfWork.SaveChangesAsync(transactionCancellationToken);
            },
            cancellationToken);
    }
}
