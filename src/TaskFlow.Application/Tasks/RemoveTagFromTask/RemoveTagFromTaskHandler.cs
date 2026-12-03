using TaskFlow.Application.Common.Abstractions;
using TaskFlow.Application.Common.Results;
using TaskFlow.Application.Tasks.Common;
using TaskFlow.Domain.Tags;
using TaskFlow.Domain.TaskTags;
using TaskFlow.Domain.Tasks;

namespace TaskFlow.Application.Tasks.RemoveTagFromTask;

public sealed class RemoveTagFromTaskHandler(
    ICurrentActor currentActor,
    IProjectRepository projectRepository,
    ITaskRepository taskRepository,
    ITagRepository tagRepository,
    IUnitOfWork unitOfWork,
    ITransactionManager transactionManager)
{
    public async Task<Result> HandleAsync(
        RemoveTagFromTaskCommand command,
        CancellationToken cancellationToken)
    {
        Result validation = RemoveTagFromTaskValidator.Validate(command);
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

                Tag? tag = await tagRepository.GetOwnedForUpdateAsync(
                    currentActor.UserId,
                    command.TagId,
                    transactionCancellationToken);

                if (tag is null)
                {
                    return Result.Failure(TaskErrors.TagNotFound());
                }

                TaskTag? relation = await taskRepository.GetTagRelationAsync(
                    currentActor.UserId,
                    task.Id,
                    tag.Id,
                    transactionCancellationToken);

                if (relation is null)
                {
                    return Result.Success();
                }

                taskRepository.RemoveTag(relation);
                return await unitOfWork.SaveChangesAsync(transactionCancellationToken);
            },
            cancellationToken);
    }
}
