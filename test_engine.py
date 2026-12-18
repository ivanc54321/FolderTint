import ctypes
import io
import os
import tempfile
from PIL import Image

from folder_ops import (
    FILE_ATTRIBUTE_HIDDEN,
    FILE_ATTRIBUTE_READONLY,
    FILE_ATTRIBUTE_SYSTEM,
    _get_current_folder_icon,
    apply_color_to_folder,
    reset_folder_color,
    undo_folder_color,
)
from icon_engine import (
    extract_group_icons,
    extract_preview_png,
    generate_app_icon,
    patch_mun_file,
)

from system_ops import IMAGERES_BACKUP, SHELL32_BACKUP

IMAGERES_SRC = IMAGERES_BACKUP if os.path.isfile(IMAGERES_BACKUP) else r"C:\Windows\SystemResources\imageres.dll.mun"
SHELL32_SRC = SHELL32_BACKUP if os.path.isfile(SHELL32_BACKUP) else r"C:\Windows\SystemResources\shell32.dll.mun"
DARK_GREY = (75, 79, 86)


def _pixels(img: Image.Image):
    return getattr(img, "get_flattened_data", img.getdata)()


def test_imageres_patch_and_verify():
    with tempfile.TemporaryDirectory() as tmp:
        dst_imageres = os.path.join(tmp, "imageres.dll.mun")
        patch_mun_file(IMAGERES_SRC, dst_imageres, [3, 4, 5, 6, 162], DARK_GREY)

        for gid in [3, 4, 5, 6, 162]:
            grp = extract_group_icons(dst_imageres, gid)
            assert len(grp["entries"]) == 8, f"Group {gid} expected 8 entries, got {len(grp['entries'])}"
            for entry in grp["entries"]:
                assert len(entry["bytes"]) > 0
                if entry["bytes"][:4] == b"\x89PNG":
                    img = Image.open(io.BytesIO(entry["bytes"]))
                    assert img.size == (256, 256)

        for gid in [3, 5, 6]:
            img = extract_preview_png(dst_imageres, gid)
            non_transparent = [(r, g, b) for (r, g, b, a) in _pixels(img) if a > 200]
            assert len(non_transparent) > 1000
            avg_r = sum(p[0] for p in non_transparent) / len(non_transparent)
            avg_g = sum(p[1] for p in non_transparent) / len(non_transparent)
            avg_b = sum(p[2] for p in non_transparent) / len(non_transparent)
            assert abs(avg_r - avg_b) < 20, f"Group {gid} still has color cast: R={avg_r:.1f}, G={avg_g:.1f}, B={avg_b:.1f}"
            assert avg_r < 140, f"Group {gid} too bright for dark grey: avg_r={avg_r:.1f}"

        img_162 = extract_preview_png(dst_imageres, 162)
        white_pixels = sum(1 for (r, g, b, a) in _pixels(img_162) if a > 200 and r > 220 and g > 220 and b > 220)
        assert white_pixels > 500, f"Group 162 lost white paper pixels (count={white_pixels})"

        dst_shell32 = os.path.join(tmp, "shell32.dll.mun")
        patch_mun_file(SHELL32_SRC, dst_shell32, [4, 5], DARK_GREY)
        for gid in [4, 5]:
            grp = extract_group_icons(dst_shell32, gid)
            assert len(grp["entries"]) >= 4

        ico_path = os.path.join(tmp, "test.ico")
        generate_app_icon(ico_path, IMAGERES_SRC, DARK_GREY)
        assert os.path.isfile(ico_path) and os.path.getsize(ico_path) > 1000


def test_gradient_patch():
    blue = (59, 130, 246)
    pink = (236, 72, 153)
    with tempfile.TemporaryDirectory() as tmp:
        dst_imageres = os.path.join(tmp, "imageres_grad.dll.mun")
        patch_mun_file(
            IMAGERES_SRC,
            dst_imageres,
            [3, 4, 5, 6, 162],
            blue,
            target_rgb2=pink,
            gradient_mode="diagonal",
        )

        img3 = extract_preview_png(dst_imageres, 3)
        w, h = img3.size
        px = list(_pixels(img3))

        tl_pixels = [
            px[y * w + x][:3]
            for y in range(40, 100)
            for x in range(30, 95)
            if px[y * w + x][3] > 200
        ]
        br_pixels = [
            px[y * w + x][:3]
            for y in range(150, 200)
            for x in range(160, 225)
            if px[y * w + x][3] > 200
        ]
        assert len(tl_pixels) > 200 and len(br_pixels) > 200
        tl_r = sum(p[0] for p in tl_pixels) / len(tl_pixels)
        tl_b = sum(p[2] for p in tl_pixels) / len(tl_pixels)
        br_r = sum(p[0] for p in br_pixels) / len(br_pixels)
        br_b = sum(p[2] for p in br_pixels) / len(br_pixels)
        assert tl_b > tl_r + 20, f"Expected blue in top-left, got R={tl_r:.1f}, B={tl_b:.1f}"
        assert br_r > br_b + 20, f"Expected pink/red in bottom-right, got R={br_r:.1f}, B={br_b:.1f}"

        img_162 = extract_preview_png(dst_imageres, 162)
        white_pixels = sum(1 for (r, g, b, a) in _pixels(img_162) if a > 200 and r > 220 and g > 220 and b > 220)
        assert white_pixels > 500, f"Gradient Group 162 lost white paper pixels (count={white_pixels})"


def test_per_folder_tint_and_reset():
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    burgundy = (122, 62, 72)
    teal = (59, 110, 115)
    slate = (74, 96, 122)
    with tempfile.TemporaryDirectory() as tmp:
        folder_a = os.path.join(tmp, "FolderA")
        folder_b = os.path.join(tmp, "FolderB")
        os.makedirs(folder_a)
        os.makedirs(folder_b)

        # Put 2 real images in FolderA so real previews are composited
        Image.new("RGB", (64, 64), (20, 220, 40)).save(os.path.join(folder_a, "green.png"))
        Image.new("RGB", (64, 64), (220, 200, 20)).save(os.path.join(folder_a, "yellow.png"))

        ok, msg = apply_color_to_folder(folder_a, burgundy)
        assert ok, msg
        ico_a_1 = _get_current_folder_icon(folder_a)
        assert ico_a_1 and os.path.isfile(ico_a_1), "FolderA icon not created"

        # Verify the generated icon includes the green preview pixels in the upper-left preview area
        with Image.open(ico_a_1) as ico_img:
            ico_rgba = ico_img.convert("RGBA")
            green_hits = sum(
                1
                for y in range(70, 120)
                for x in range(42, 105)
                if ico_rgba.getpixel((x, y))[1] > 160 and ico_rgba.getpixel((x, y))[0] < 80
            )
            assert green_hits > 100, f"Expected real green preview pixels in FolderA icon, got {green_hits}"

        ini_path = os.path.join(folder_a, "desktop.ini")
        ini_attrs = kernel32.GetFileAttributesW(ini_path)
        assert (ini_attrs & FILE_ATTRIBUTE_HIDDEN) and (ini_attrs & FILE_ATTRIBUTE_SYSTEM), f"Bad desktop.ini attrs: {ini_attrs}"
        dir_attrs = kernel32.GetFileAttributesW(folder_a)
        assert dir_attrs & FILE_ATTRIBUTE_READONLY, f"Folder missing READONLY attr: {dir_attrs}"

        # Color FolderB separately
        ok_b, msg_b = apply_color_to_folder(folder_b, teal)
        assert ok_b, msg_b
        ico_b = _get_current_folder_icon(folder_b)
        assert ico_b and os.path.isfile(ico_b)

        # Recolor FolderA again, then undo FolderA -> should revert to Burgundy while FolderB stays Teal
        ok_a2, msg_a2 = apply_color_to_folder(folder_a, slate)
        assert ok_a2, msg_a2
        assert _get_current_folder_icon(folder_a) != ico_a_1

        ok_u1, msg_u1 = undo_folder_color(folder_a)
        assert ok_u1, msg_u1
        assert _get_current_folder_icon(folder_a) == ico_a_1, "FolderA did not revert to previous Burgundy icon"
        assert _get_current_folder_icon(folder_b) == ico_b, "FolderB was unexpectedly modified!"

        # Undo FolderA a second time -> should reset FolderA to default while FolderB still stays Teal
        ok_u2, msg_u2 = undo_folder_color(folder_a)
        assert ok_u2, msg_u2
        assert not os.path.exists(ini_path), "desktop.ini was not removed on second undo"
        dir_attrs_after = kernel32.GetFileAttributesW(folder_a)
        assert not (dir_attrs_after & FILE_ATTRIBUTE_READONLY), "Folder READONLY attr not cleared"
        assert _get_current_folder_icon(folder_b) == ico_b, "FolderB was unexpectedly modified on second undo!"

        # Clean up FolderB
        reset_folder_color(folder_b)


if __name__ == "__main__":
    test_imageres_patch_and_verify()
    test_gradient_patch()
    test_per_folder_tint_and_reset()
    print("ALL ENGINE TESTS PASSED")
