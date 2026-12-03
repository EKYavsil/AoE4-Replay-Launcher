"""Tests for the QR reconstruction and the Steam Guard prompt classification.

``qr_block_sample.bin`` keeps the exact byte framing of a real
``DepotDownloader -qr`` console capture (the lines before the block, CR+LF row
ends, the OEM dark glyph, two characters per module), so it pins the format we
parse. Its modules are synthetic: three finder patterns, timing lines and a
seeded random fill. It encodes no sign-in challenge.
"""

from __future__ import annotations

from pathlib import Path

from aoe4replay import depot, steamqr

FIXTURE = Path(__file__).parent / "fixtures" / "qr_block_sample.bin"


def _matrix_from_capture() -> list[list[bool]]:
    asm = steamqr.QrAssembler()
    for line in FIXTURE.read_bytes().split(b"\n"):
        matrix = asm.feed_line(line)
        if matrix is not None:
            return matrix
    raise AssertionError("the assembler never emitted a QR matrix")


def _is_finder(matrix: list[list[bool]], top: int, left: int) -> bool:
    """A QR finder pattern is a 7x7 box: dark border + dark 3x3 centre."""
    for r in range(7):
        for c in range(7):
            border = r in (0, 6) or c in (0, 6)
            centre = 2 <= r <= 4 and 2 <= c <= 4
            expected = border or centre
            if matrix[top + r][left + c] != expected:
                return False
    return True


def test_assembler_reconstructs_square_matrix() -> None:
    matrix = _matrix_from_capture()
    assert len(matrix) == 37  # 29-module QR + 4-module quiet zone each side
    assert all(len(row) == 37 for row in matrix)


def test_reconstructed_matrix_has_three_finder_patterns() -> None:
    matrix = _matrix_from_capture()
    q, n = 4, len(matrix)  # quiet zone width, full side
    assert _is_finder(matrix, q, q)  # top-left
    assert _is_finder(matrix, q, n - q - 7)  # top-right
    assert _is_finder(matrix, n - q - 7, q)  # bottom-left


def test_block_to_matrix_downsamples_two_chars_per_module() -> None:
    # 2 rows x 2 modules; each module is two chars wide, dark = any non-space byte.
    block = [b"\xdb\xdb  ", b"  \xdb\xdb"]
    matrix = steamqr.block_to_matrix(block)
    assert matrix == [[True, False], [False, True]]


def test_assembler_ignores_log_lines_before_the_qr() -> None:
    asm = steamqr.QrAssembler()
    assert asm.feed_line(b"Connecting to Steam3... Done!") is None
    assert asm.feed_line(b"Logging in with QR code...") is None


def test_classify_2fa_distinguishes_each_method() -> None:
    confirm = "steam guard! use the steam mobile app to confirm your sign in..."
    device = "steam guard! please enter your 2-factor auth code from your authenticator app:"
    email = "steam guard! please enter the auth code sent to the email at a***@gmail.com:"
    assert depot._classify_2fa(confirm) == "confirm"
    assert depot._classify_2fa(device) == "device"
    assert depot._classify_2fa(email) == "email"
    assert depot._classify_2fa("logging in with qr code...") is None


def test_email_address_is_extracted_from_the_prompt() -> None:
    line = "STEAM GUARD! Please enter the auth code sent to the email at a***@gmail.com: "
    match = depot._EMAIL_RE.search(line)
    assert match and match.group(1) == "a***@gmail.com"


def test_account_name_is_extracted_from_qr_success() -> None:
    line = (
        "Success! Next time you can login with -username my_player "
        "-remember-password instead of -qr."
    )
    match = depot._ACCOUNT_RE.search(line)
    assert match and match.group(1) == "my_player"
