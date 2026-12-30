from django.contrib import admin
from .models import Section, Level, Subject, Topic, Subtopic, Lesson, Assessment
from edushop.models import ClubProduct, LessonProduct

from .club_models import (Choice, Club, ClubSubscription, DiscussionMessage, Note, PracticalProject, Question,
                          RoleModel)
from .learning import is_real
from .learning_models import QuizAttempt
from .piece_models import LessonPiece

@admin.register(Section)
class SectionAdmin(admin.ModelAdmin):
    list_display = ('name', 'description')
    search_fields = ('name',)

@admin.register(Level)
class LevelAdmin(admin.ModelAdmin):
    list_display = ('name', 'section', 'order')
    list_filter = ('section',)
    search_fields = ('name',)
    ordering = ('section', 'order')

@admin.register(Subject)
class SubjectAdmin(admin.ModelAdmin):
    list_display = ('name', 'level', 'order')
    list_filter = ('level__section', 'level')
    search_fields = ('name',)
    ordering = ('level', 'order')

@admin.register(Topic)
class TopicAdmin(admin.ModelAdmin):
    list_display = ('title', 'subject', 'order')
    list_filter = ('subject__level__section', 'subject__level', 'subject')
    search_fields = ('title', 'description')
    ordering = ('subject', 'order')

@admin.register(Subtopic)
class SubtopicAdmin(admin.ModelAdmin):
    list_display = ('title', 'topic', 'order')
    list_filter = ('topic__subject__level', 'topic__subject', 'topic')
    search_fields = ('title', 'description')
    ordering = ('topic', 'order')

class LessonPieceInline(admin.StackedInline):
    model = LessonPiece
    extra = 0
    fields = [('kind', 'order'), 'title', 'text', 'lines', 'image', 'video_url']
    verbose_name_plural = 'Pieces: look, try it, do it, read, watch'


class LessonShopProductInline(admin.TabularInline):
    model = LessonProduct
    extra = 0
    autocomplete_fields = ['product']
    fields = ['product', 'note', 'instead', 'position']
    verbose_name = 'Shop product'
    verbose_name_plural = 'You will need (shop products this lesson uses)'


@admin.register(Lesson)
class LessonAdmin(admin.ModelAdmin):
    inlines = [LessonPieceInline, LessonShopProductInline]
    list_display = ('title', 'subtopic', 'order', 'is_published')
    list_filter = ('is_published', 'subtopic__topic__subject')
    search_fields = ('title', 'content', 'objectives')
    ordering = ('subtopic', 'order')

class ChoiceInline(admin.TabularInline):
    model = Choice
    extra = 0
    min_num = 2


@admin.register(Question)
class QuestionAdmin(admin.ModelAdmin):
    """Write the answers here and tick the right one."""
    inlines = [ChoiceInline]
    list_display = ('text', 'assessment', 'checks_understanding')
    list_filter = ('assessment__lesson__subtopic__topic__subject__level',)
    search_fields = ('text', 'assessment__title')
    autocomplete_fields = ['assessment']

    def get_queryset(self, request):
        return super().get_queryset(request).select_related('assessment').prefetch_related('choices')

    @admin.display(boolean=True, description='Real question')
    def checks_understanding(self, question):
        return is_real(question)


class QuestionInline(admin.TabularInline):
    model = Question
    extra = 1
    fields = ('text', 'order')
    show_change_link = True


@admin.register(Assessment)
class AssessmentAdmin(admin.ModelAdmin):
    inlines = [QuestionInline]
    autocomplete_fields = ['lesson']
    list_display = ('title', 'lesson', 'real_questions', 'order')
    list_select_related = ('lesson',)

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related('questions__choices')

    @admin.display(description='Real questions')
    def real_questions(self, assessment):
        return sum(is_real(question) for question in assessment.questions.all())

    list_filter = ('lesson__subtopic__topic__subject',)
    search_fields = ('title', 'description')
    ordering = ('lesson', 'order')

class ClubShopProductInline(admin.TabularInline):
    model = ClubProduct
    extra = 0
    autocomplete_fields = ['product']
    fields = ['product', 'role', 'note', 'position']
    verbose_name = 'Shop product'
    verbose_name_plural = 'Shop products (practical kit and recommendations)'


@admin.register(Club)
class ClubAdmin(admin.ModelAdmin):
    inlines = [ClubShopProductInline]
    list_display = ('name', 'level', 'type', 'popular')
    list_filter = ('type', 'popular', 'level__section')
    search_fields = ('name', 'description')
    ordering = ('name',)
@admin.register(Note)
class NoteAdmin(admin.ModelAdmin):
    list_display = ('header', 'club', 'created_at')
    list_filter = ('club',)
    search_fields = ('header', 'content')
    ordering = ('-created_at',)
@admin.register(RoleModel)
class RoleModelAdmin(admin.ModelAdmin):
    list_display = ('name', 'club')
    search_fields = ('name', 'contribution')
    ordering = ('name',)
@admin.register(PracticalProject)
class PracticalProjectAdmin(admin.ModelAdmin):
    list_display = ('title', 'club')
    search_fields = ('title', 'description')
    ordering = ('title',)
@admin.register(DiscussionMessage)
class DiscussionMessageAdmin(admin.ModelAdmin):
    list_display = ('user', 'club', 'time')
    list_filter = ('club',)
    search_fields = ('user', 'comment')
    ordering = ('-time',)


@admin.register(ClubSubscription)
class ClubSubscriptionAdmin(admin.ModelAdmin):
    list_display = ("user", "club", "status", "expires_at", "created_at")
    list_filter = ("status", "club")
    search_fields = ("user__username", "club__name")
    ordering = ("-created_at",)


@admin.register(QuizAttempt)
class QuizAttemptAdmin(admin.ModelAdmin):
    """What learners scored. Read only: attempts are made by the site."""
    list_display = ('user', 'club', 'lesson', 'score', 'total', 'passed', 'created_at')
    list_filter = ('passed', 'club')
    search_fields = ('user__username', 'user__email', 'lesson__title')
    list_select_related = ('user', 'club', 'lesson')

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False
