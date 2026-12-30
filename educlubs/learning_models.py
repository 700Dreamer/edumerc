"""What each learner has done in a club: lessons opened and finished, and every quiz answer."""
from django.conf import settings
from django.db import models


class LessonProgress(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='lesson_progress')
    lesson = models.ForeignKey('educlubs.Lesson', on_delete=models.CASCADE, related_name='progress')
    started_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True, help_text='When the learner said they had read it.')

    class Meta:
        verbose_name_plural = 'lesson progress'
        constraints = [models.UniqueConstraint(fields=['user', 'lesson'], name='lesson_progress_once')]

    def __str__(self):
        return f'{self.user} in {self.lesson}'


class QuizAttempt(models.Model):
    user = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name='quiz_attempts')
    club = models.ForeignKey('educlubs.Club', on_delete=models.SET_NULL, null=True, related_name='quiz_attempts')
    lesson = models.ForeignKey('educlubs.Lesson', on_delete=models.CASCADE, null=True, blank=True,
                               related_name='quiz_attempts', help_text='Empty for a practice test across the club.')
    score = models.PositiveSmallIntegerField()
    total = models.PositiveSmallIntegerField()
    passed = models.BooleanField()
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ['-created_at', '-id']
        indexes = [models.Index(fields=['user', 'lesson'])]

    def __str__(self):
        return f'{self.user}: {self.score}/{self.total} in {self.lesson or "practice test"}'


class QuizAnswer(models.Model):
    attempt = models.ForeignKey(QuizAttempt, on_delete=models.CASCADE, related_name='answers')
    question = models.ForeignKey('educlubs.Question', on_delete=models.CASCADE, related_name='answers')
    choice = models.ForeignKey('educlubs.Choice', on_delete=models.SET_NULL, null=True, blank=True, related_name='+')
    correct = models.BooleanField()
