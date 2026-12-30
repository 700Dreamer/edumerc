"""What a lesson holds besides its video and notes: any mix of pieces, in the order the teacher wants."""
from django.core.exceptions import ValidationError
from django.db import models


class LessonPiece(models.Model):
    PICTURE, QUESTION, ACTIVITY, TEXT, VIDEO = 'picture', 'question', 'activity', 'text', 'video'
    KINDS = ((PICTURE, 'Look: a picture'), (QUESTION, 'Try it: a question'), (ACTIVITY, 'Do it: steps to follow'),
             (TEXT, 'Read: more notes'), (VIDEO, 'Watch: a video'))

    lesson = models.ForeignKey('educlubs.Lesson', on_delete=models.CASCADE, related_name='pieces')
    kind = models.CharField(max_length=10, choices=KINDS)
    title = models.CharField(max_length=120, blank=True, help_text='Leave empty for "Look", "Try it" and so on.')
    text = models.TextField(blank=True, help_text='The notes, the question, or the words under the picture.')
    lines = models.TextField(blank=True, help_text='One per line. For a question: the answers, with * before the right '
                                                   'one. For an activity: the steps.')
    image = models.ImageField(upload_to='lessons/', blank=True, null=True)
    video_url = models.URLField(blank=True)
    order = models.PositiveIntegerField(default=0, help_text="Pieces come after the lesson's own video and notes.")

    class Meta:
        ordering = ['order', 'id']

    def __str__(self):
        return f'{self.get_kind_display()} in {self.lesson}'

    def listed(self):
        return [line.strip() for line in self.lines.splitlines() if line.strip()]

    def answers(self):
        """[(text, is right)] for a question."""
        return [(line.lstrip('*').strip(), line.startswith('*')) for line in self.listed()]

    def clean(self):
        if self.kind == self.PICTURE and not (self.image and self.text.strip()):
            raise ValidationError('Add the picture, and words that say what it shows.')
        if self.kind == self.QUESTION and (not self.text.strip() or len(self.answers()) < 2
                                           or sum(right for _, right in self.answers()) != 1):
            raise ValidationError('Write the question and at least two answers, with * before the one that is right.')
        if self.kind == self.ACTIVITY and not self.listed():
            raise ValidationError('Write at least one step.')
        if self.kind == self.TEXT and not self.text.strip():
            raise ValidationError('Write the notes.')
        if self.kind == self.VIDEO and not self.video_url:
            raise ValidationError("Add the video's address.")
