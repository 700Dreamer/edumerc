from django.db import models
from django.contrib.auth.models import AbstractUser
from django.db.models.signals import post_save
from django.dispatch import receiver


class User(AbstractUser):
    ROLE_CHOICES = (
        ('STUDENT', 'Student'),
        ('TEACHER', 'Teacher'),
        ('PARENT', 'Parent'),
        ('SCHOOL', 'School'),
        ('ADMIN', 'Admin'),
    )
    # What people may choose for themselves; ADMIN is only given in the admin
    PUBLIC_ROLES = ('STUDENT', 'TEACHER', 'PARENT', 'SCHOOL')
    email = models.EmailField(unique=True)
    role = models.CharField(max_length=10, choices=ROLE_CHOICES, default='STUDENT')
    is_coach = models.BooleanField(default=False, help_text="Set to True when a teacher is promoted to a coach/tutor.")

    def __str__(self):
        return f"{self.username} ({self.role})"

class Profile(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='profile')
    bio = models.TextField(max_length=500, blank=True)
    avatar = models.ImageField(upload_to='avatars/', null=True, blank=True)
    preferences = models.JSONField(default=dict, blank=True)
    marketing_opt_in = models.BooleanField(default=False, help_text="Agreed to receive promotional emails.")
    marketing_opt_in_at = models.DateTimeField(null=True, blank=True, help_text='When the choice was last made.')
    email_suppressed_at = models.DateTimeField(
        null=True, blank=True,
        help_text="Set when the address bounces or the user complains; no email is sent while set.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    def __str__(self):
        return f"Profile of {self.user.username}"


@receiver(post_save, sender=User)
def create_user_profile(sender, instance, created, **kwargs):
    if created:
        # Use get_or_create to avoid duplicates
        Profile.objects.get_or_create(user=instance)

