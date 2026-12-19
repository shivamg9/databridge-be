from django.contrib.auth.base_user import AbstractBaseUser, BaseUserManager
from django.db import models
from django.utils import timezone

from .roles import Role, permissions_for


class UserManager(BaseUserManager):
    use_in_migrations = True

    def create_user(self, email: str, password: str | None, *, name: str, role: str, **extra):
        if not email:
            raise ValueError("A user needs an email address.")
        user = self.model(email=self.normalize_email(email).lower(), name=name, role=role, **extra)
        user.set_password(password)
        user.save(using=self._db)
        return user


class User(AbstractBaseUser):
    """A console user. Signs in with email and password; the role decides what they may do."""

    email = models.EmailField(unique=True)
    name = models.CharField(max_length=200)
    role = models.CharField(max_length=20, choices=Role.choices)
    is_active = models.BooleanField(default=True)
    date_joined = models.DateTimeField(default=timezone.now)

    objects = UserManager()

    USERNAME_FIELD = "email"
    EMAIL_FIELD = "email"
    REQUIRED_FIELDS = ["name", "role"]

    class Meta:
        db_table = "app_user"
        constraints = [models.CheckConstraint(condition=models.Q(role__in=Role.values), name="app_user_role_valid")]

    def __str__(self) -> str:
        return self.email

    @property
    def permissions(self) -> frozenset[str]:
        return permissions_for(self.role) if self.is_active else frozenset()

    def has_app_perm(self, perm: str) -> bool:
        return perm in self.permissions
