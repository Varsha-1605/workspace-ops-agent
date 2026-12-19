import re

from pydantic import BaseModel, ConfigDict, Field, field_validator

PLACEHOLDER_PATTERN = re.compile(r"\[(your|sender|recipient|company)?\s*(name|title|company)\]", re.IGNORECASE)


class ReadSheetInput(BaseModel):
    """Arguments for read_sheet."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    sheet_id: str = Field(min_length=1, description="Google Sheet ID or full sheet URL")
    cell_range: str = Field(min_length=1, description="Range in A1 notation, for example 'Tasks!A1:E50'")


class SendEmailInput(BaseModel):
    """Arguments for send_email."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    to: list[str] = Field(min_length=1, max_length=20, description="Recipient email addresses")
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=5000)

    @field_validator("subject", "body")
    @classmethod
    def reject_placeholders(cls, text: str) -> str:
        """Refuse text that still has a placeholder like [Your Name].

        Args:
            text: Subject or body text.

        Returns:
            The text, if it has no placeholder.
        """
        if PLACEHOLDER_PATTERN.search(text):
            raise ValueError("contains a placeholder like [Your Name]; replace it with real text")
        return text


class CreateEventInput(BaseModel):
    """Arguments for create_event."""
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    title: str = Field(min_length=1, max_length=200)
    start_time: str = Field(description="ISO 8601 with timezone, for example 2026-12-20T15:00:00+05:30")
    end_time: str = Field(description="ISO 8601 with timezone, for example 2026-12-20T15:30:00+05:30")
    attendees: list[str] = Field(default_factory=list, max_length=20, description="Attendee email addresses")
