"""Widgets that keep their English text and show it in the language of the program, see words."""

from __future__ import annotations

from PySide6 import QtWidgets

from .words import tr


class Worded:
    """Before a class of Qt: its texts are set in English, and reword() shows them again after a change of language."""

    def __init__(self, *args) -> None:
        self._english: dict[str, str] = {}      # the name of the method that shows it, and the English text
        super().__init__(*args)

    def _set(self, method: str, text: str) -> None:
        self._english[method] = text
        getattr(super(), method)(tr(text))

    def setAccessibleName(self, name: str) -> None:
        self._set("setAccessibleName", name)

    def setAccessibleDescription(self, description: str) -> None:
        self._set("setAccessibleDescription", description)

    def reword(self) -> None:
        for method, text in self._english.items():
            getattr(super(), method)(tr(text))


class _Text(Worded):
    def __init__(self, text: str = "") -> None:
        super().__init__()
        if text:
            self.setText(text)

    def setText(self, text: str) -> None:
        self._set("setText", text)

    def english(self) -> str:
        """The text in English, for a report."""
        return self._english.get("setText", "")


class QLabel(_Text, QtWidgets.QLabel):
    pass


class QPushButton(_Text, QtWidgets.QPushButton):
    pass


class _Edit(Worded):
    def setPlaceholderText(self, text: str) -> None:
        self._set("setPlaceholderText", text)


class QLineEdit(_Edit, QtWidgets.QLineEdit):
    pass


class QPlainTextEdit(_Edit, QtWidgets.QPlainTextEdit):
    pass
