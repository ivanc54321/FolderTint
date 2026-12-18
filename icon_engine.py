import colorsys
import ctypes
from ctypes import wintypes
import io
import os
import pefile
import shutil
import struct
from PIL import Image

kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

LOAD_LIBRARY_AS_DATAFILE = 0x00000002
RT_ICON = 3
RT_GROUP_ICON = 14
WIN11_YELLOW_MID_L = 0.62

ENUMRESLANGPROCW = ctypes.WINFUNCTYPE(
    wintypes.BOOL,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.WORD,
    ctypes.c_void_p,
)

kernel32.LoadLibraryExW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p, wintypes.DWORD]
kernel32.LoadLibraryExW.restype = ctypes.c_void_p

kernel32.FreeLibrary.argtypes = [ctypes.c_void_p]
kernel32.FreeLibrary.restype = wintypes.BOOL

kernel32.EnumResourceLanguagesW.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    ENUMRESLANGPROCW,
    ctypes.c_void_p,
]
kernel32.EnumResourceLanguagesW.restype = wintypes.BOOL

kernel32.FindResourceExW.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.WORD,
]
kernel32.FindResourceExW.restype = ctypes.c_void_p

kernel32.LoadResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
kernel32.LoadResource.restype = ctypes.c_void_p

kernel32.LockResource.argtypes = [ctypes.c_void_p]
kernel32.LockResource.restype = ctypes.c_void_p

kernel32.SizeofResource.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
kernel32.SizeofResource.restype = wintypes.DWORD

kernel32.BeginUpdateResourceW.argtypes = [wintypes.LPCWSTR, wintypes.BOOL]
kernel32.BeginUpdateResourceW.restype = ctypes.c_void_p

kernel32.UpdateResourceW.argtypes = [
    ctypes.c_void_p,
    ctypes.c_void_p,
    ctypes.c_void_p,
    wintypes.WORD,
    ctypes.c_void_p,
    wintypes.DWORD,
]
kernel32.UpdateResourceW.restype = wintypes.BOOL

kernel32.EndUpdateResourceW.argtypes = [ctypes.c_void_p, wintypes.BOOL]
kernel32.EndUpdateResourceW.restype = wintypes.BOOL


def get_resource_language(hmod: int, res_type: int, res_id: int) -> int:
    """Return the exact wLanguage ID for a resource, falling back to 1033."""
    langs = []

    @ENUMRESLANGPROCW
    def _cb(_h, _t, _n, w_lang, _lp):
        langs.append(int(w_lang))
        return False

    kernel32.EnumResourceLanguagesW(
        hmod,
        ctypes.c_void_p(res_type),
        ctypes.c_void_p(res_id),
        _cb,
        None,
    )
    return langs[0] if langs else 1033


def _read_resource_bytes(hmod: int, res_type: int, res_id: int, lang_id: int) -> bytes:
    hres = kernel32.FindResourceExW(
        hmod,
        ctypes.c_void_p(res_type),
        ctypes.c_void_p(res_id),
        lang_id,
    )
    if not hres:
        err = ctypes.get_last_error()
        raise OSError(f"FindResourceExW failed for type={res_type}, id={res_id}, lang={lang_id} (err={err})")
    size = kernel32.SizeofResource(hmod, hres)
    hdata = kernel32.LoadResource(hmod, hres)
    if not hdata:
        err = ctypes.get_last_error()
        raise OSError(f"LoadResource failed for type={res_type}, id={res_id} (err={err})")
    ptr = kernel32.LockResource(hdata)
    if not ptr:
        raise OSError(f"LockResource failed for type={res_type}, id={res_id}")
    return ctypes.string_at(ptr, size)


def extract_group_icons(mun_path: str, group_id: int) -> dict:
    """Extract RT_GROUP_ICON metadata and all member RT_ICON entries from a .mun/.dll."""
    hmod = kernel32.LoadLibraryExW(mun_path, None, LOAD_LIBRARY_AS_DATAFILE)
    if not hmod:
        err = ctypes.get_last_error()
        raise OSError(f"LoadLibraryExW failed for {mun_path} (err={err})")
    try:
        group_lang = get_resource_language(hmod, RT_GROUP_ICON, group_id)
        group_bytes = _read_resource_bytes(hmod, RT_GROUP_ICON, group_id, group_lang)
        reserved, rtype, count = struct.unpack_from("<HHH", group_bytes, 0)
        entries = []
        for i in range(count):
            offset = 6 + i * 14
            w, h, cc, res, planes, bpp, sz, icon_id = struct.unpack_from("<BBBBHHIH", group_bytes, offset)
            icon_lang = get_resource_language(hmod, RT_ICON, icon_id)
            icon_bytes = _read_resource_bytes(hmod, RT_ICON, icon_id, icon_lang)
            entries.append(
                {
                    "w": w,
                    "h": h,
                    "cc": cc,
                    "res": res,
                    "planes": planes,
                    "bpp": bpp,
                    "sz": sz,
                    "icon_id": icon_id,
                    "lang_id": icon_lang,
                    "bytes": icon_bytes,
                }
            )
        return {
            "group_id": group_id,
            "lang_id": group_lang,
            "reserved": reserved,
            "rtype": rtype,
            "entries": entries,
        }
    finally:
        kernel32.FreeLibrary(hmod)


def extract_preview_png(mun_path: str, group_id: int) -> Image.Image:
    """Extract the 256x256 PNG (or largest available icon) from an icon group as RGBA."""
    group = extract_group_icons(mun_path, group_id)
    for entry in group["entries"]:
        if entry["bytes"][:4] == b"\x89PNG":
            return Image.open(io.BytesIO(entry["bytes"])).convert("RGBA")
    raise ValueError(f"No 256x256 PNG found in group {group_id} of {mun_path}")


def _build_gradient_lut(
    target_rgb: tuple[int, int, int],
    target_rgb2: tuple[int, int, int],
    brightness: float,
    saturation_scale: float,
) -> list[tuple[float, float, float]]:
    r1, g1, b1 = target_rgb
    r2, g2, b2 = target_rgb2
    lut = []
    for i in range(256):
        t = i / 255.0
        r = (r1 + (r2 - r1) * t) / 255.0
        g = (g1 + (g2 - g1) * t) / 255.0
        b = (b1 + (b2 - b1) * t) / 255.0
        th, tl, ts = colorsys.rgb_to_hls(r, g, b)
        target_s = min(1.0, max(0.0, ts * saturation_scale))
        l_ratio = (tl / WIN11_YELLOW_MID_L) * brightness
        lut.append((th, l_ratio, target_s))
    return lut


def recolor_rgba_image(
    img: Image.Image,
    target_rgb: tuple[int, int, int],
    brightness: float = 1.0,
    saturation_scale: float = 1.0,
    selective_yellow: bool = False,
    target_rgb2: tuple[int, int, int] | None = None,
    gradient_mode: str = "solid",
) -> Image.Image:
    """Recolor yellow/amber folder pixels while preserving shadows, highlights, and white paper."""
    rgba = img.convert("RGBA")
    w, h = rgba.size
    use_gradient = gradient_mode != "solid" and target_rgb2 is not None

    if use_gradient:
        lut = _build_gradient_lut(target_rgb, target_rgb2, brightness, saturation_scale)
    else:
        tr, tg, tb = target_rgb
        th, tl, ts = colorsys.rgb_to_hls(tr / 255.0, tg / 255.0, tb / 255.0)
        target_s = min(1.0, max(0.0, ts * saturation_scale))
        l_ratio = (tl / WIN11_YELLOW_MID_L) * brightness

    pixels = getattr(rgba, "get_flattened_data", rgba.getdata)()
    out_pixels = []
    denom_x = max(1, w - 1)
    denom_y = max(1, h - 1)

    for idx, (r, g, b, a) in enumerate(pixels):
        if a == 0:
            out_pixels.append((r, g, b, 0))
            continue

        if selective_yellow:
            should_recolor = (r > b + 12) and (g > b + 6)
        else:
            should_recolor = (r > b + 8) or (g > b + 5)

        if not should_recolor:
            out_pixels.append((r, g, b, a))
            continue

        if use_gradient:
            y = idx // w
            x = idx % w
            nx = min(1.0, max(0.0, (x / denom_x - 0.06) / 0.88))
            ny = min(1.0, max(0.0, (y / denom_y - 0.13) / 0.69))
            if gradient_mode == "diagonal":
                t = (nx + ny) * 0.5
            elif gradient_mode == "vertical":
                t = ny
            else:
                t = nx
            th, l_ratio, target_s = lut[int(t * 255)]

        _, orig_l, _ = colorsys.rgb_to_hls(r / 255.0, g / 255.0, b / 255.0)
        new_l = min(1.0, max(0.0, orig_l * l_ratio))
        nr, ng, nb = colorsys.hls_to_rgb(th, new_l, target_s)
        out_pixels.append((int(round(nr * 255)), int(round(ng * 255)), int(round(nb * 255)), a))

    out_img = Image.new("RGBA", rgba.size)
    out_img.putdata(out_pixels)
    return out_img


def recolor_rt_icon_bytes(
    raw_bytes: bytes,
    target_rgb: tuple[int, int, int],
    brightness: float = 1.0,
    saturation_scale: float = 1.0,
    selective_yellow: bool = False,
    target_rgb2: tuple[int, int, int] | None = None,
    gradient_mode: str = "solid",
) -> bytes:
    """Recolor a single RT_ICON resource payload (PNG or 32-bit uncompressed DIB)."""
    if raw_bytes[:4] == b"\x89PNG":
        img = Image.open(io.BytesIO(raw_bytes)).convert("RGBA")
        recolored = recolor_rgba_image(
            img,
            target_rgb,
            brightness=brightness,
            saturation_scale=saturation_scale,
            selective_yellow=selective_yellow,
            target_rgb2=target_rgb2,
            gradient_mode=gradient_mode,
        )
        buf = io.BytesIO()
        recolored.save(buf, format="PNG", optimize=True)
        return buf.getvalue()

    if len(raw_bytes) < 40:
        return raw_bytes

    (
        bi_size,
        bi_width,
        bi_height,
        _bi_planes,
        bi_bit_count,
        bi_compression,
        _bi_size_image,
        _bi_x_ppm,
        _bi_y_ppm,
        _bi_clr_used,
        _bi_clr_important,
    ) = struct.unpack_from("<IiiHHIIiiII", raw_bytes, 0)

    if bi_size != 40 or bi_bit_count != 32 or bi_compression != 0:
        return raw_bytes

    w = bi_width
    h = abs(bi_height) // 2
    if w <= 0 or h <= 0:
        return raw_bytes

    pixel_byte_count = w * h * 4
    if len(raw_bytes) < 40 + pixel_byte_count:
        return raw_bytes

    header = raw_bytes[:40]
    bgra_data = raw_bytes[40 : 40 + pixel_byte_count]
    trailing_mask = raw_bytes[40 + pixel_byte_count :]

    img = Image.frombytes("RGBA", (w, h), bgra_data, "raw", "BGRA")
    if bi_height > 0:
        img = img.transpose(Image.FLIP_TOP_BOTTOM)

    recolored = recolor_rgba_image(
        img,
        target_rgb,
        brightness=brightness,
        saturation_scale=saturation_scale,
        selective_yellow=selective_yellow,
        target_rgb2=target_rgb2,
        gradient_mode=gradient_mode,
    )

    if bi_height > 0:
        recolored = recolored.transpose(Image.FLIP_TOP_BOTTOM)

    new_bgra = recolored.tobytes("raw", "BGRA")
    return header + new_bgra + trailing_mask


def patch_mun_file(
    src_mun: str,
    dst_mun: str,
    group_ids: list[int],
    target_rgb: tuple[int, int, int],
    brightness: float = 1.0,
    saturation_scale: float = 1.0,
    target_rgb2: tuple[int, int, int] | None = None,
    gradient_mode: str = "solid",
) -> None:
    """Copy src_mun to dst_mun and recolor the specified RT_GROUP_ICONs in dst_mun via PE .rsrc patching."""
    os.makedirs(os.path.dirname(os.path.abspath(dst_mun)), exist_ok=True)
    with open(src_mun, "rb") as f:
        buf = bytearray(f.read())

    pe = pefile.PE(data=bytes(buf), fast_load=True)
    pe.parse_data_directories(
        directories=[pefile.DIRECTORY_ENTRY["IMAGE_DIRECTORY_ENTRY_RESOURCE"]]
    )

    icon_map = {}
    group_map = {}
    for type_entry in pe.DIRECTORY_ENTRY_RESOURCE.entries:
        tid = type_entry.id
        if tid not in (RT_ICON, RT_GROUP_ICON):
            continue
        target_map = icon_map if tid == RT_ICON else group_map
        for name_entry in type_entry.directory.entries:
            if name_entry.id is not None and name_entry.directory.entries:
                target_map[name_entry.id] = name_entry.directory.entries[0].data.struct

    rsrc_sec = pe.sections[-1]
    if not rsrc_sec.Name.startswith(b".rsrc"):
        raise ValueError(f"Expected last section to be .rsrc in {src_mun}, got {rsrc_sec.Name!r}")

    rsrc_end_vsize = rsrc_sec.Misc_VirtualSize

    def _read_res(data_struct) -> bytes:
        off = pe.get_offset_from_rva(data_struct.OffsetToData)
        return bytes(buf[off : off + data_struct.Size])

    def _write_res(data_struct, new_bytes: bytes) -> None:
        nonlocal rsrc_end_vsize
        struct_off = data_struct.get_file_offset()
        if len(new_bytes) <= data_struct.Size:
            off = pe.get_offset_from_rva(data_struct.OffsetToData)
            buf[off : off + len(new_bytes)] = new_bytes
            pad_len = data_struct.Size - len(new_bytes)
            if pad_len > 0:
                buf[off + len(new_bytes) : off + data_struct.Size] = b"\x00" * pad_len
            struct.pack_into("<I", buf, struct_off + 4, len(new_bytes))
        else:
            new_rel = (rsrc_end_vsize + 7) & ~7
            new_rva = rsrc_sec.VirtualAddress + new_rel
            new_off = rsrc_sec.PointerToRawData + new_rel
            needed = new_off + len(new_bytes)
            if len(buf) < needed:
                buf.extend(b"\x00" * (needed - len(buf)))
            buf[new_off : new_off + len(new_bytes)] = new_bytes
            struct.pack_into("<II", buf, struct_off, new_rva, len(new_bytes))
            rsrc_end_vsize = new_rel + len(new_bytes)

    for gid in group_ids:
        if gid not in group_map:
            raise KeyError(f"RT_GROUP_ICON id={gid} not found in {src_mun}")
        grp_struct = group_map[gid]
        grp_bytes = _read_res(grp_struct)
        reserved, rtype, count = struct.unpack_from("<HHH", grp_bytes, 0)
        selective = gid == 162

        new_grp = bytearray(struct.pack("<HHH", reserved, rtype, count))
        for i in range(count):
            w, h, cc, res, planes, bpp, _sz, icon_id = struct.unpack_from("<BBBBHHIH", grp_bytes, 6 + i * 14)
            if icon_id not in icon_map:
                raise KeyError(f"RT_ICON id={icon_id} (group {gid}) not found in {src_mun}")
            icon_struct = icon_map[icon_id]
            orig_icon_bytes = _read_res(icon_struct)
            new_icon_bytes = recolor_rt_icon_bytes(
                orig_icon_bytes,
                target_rgb,
                brightness=brightness,
                saturation_scale=saturation_scale,
                selective_yellow=selective,
                target_rgb2=target_rgb2,
                gradient_mode=gradient_mode,
            )
            _write_res(icon_struct, new_icon_bytes)
            new_grp.extend(
                struct.pack(
                    "<BBBBHHIH",
                    w,
                    h,
                    cc,
                    res,
                    planes,
                    bpp,
                    len(new_icon_bytes),
                    icon_id,
                )
            )

        _write_res(grp_struct, bytes(new_grp))

    if rsrc_end_vsize > rsrc_sec.Misc_VirtualSize:
        file_align = pe.OPTIONAL_HEADER.FileAlignment
        sec_align = pe.OPTIONAL_HEADER.SectionAlignment
        new_raw_size = ((rsrc_end_vsize + file_align - 1) // file_align) * file_align
        needed_total = rsrc_sec.PointerToRawData + new_raw_size
        if len(buf) < needed_total:
            buf.extend(b"\x00" * (needed_total - len(buf)))

        sec_off = rsrc_sec.get_file_offset()
        struct.pack_into("<I", buf, sec_off + 8, rsrc_end_vsize)
        struct.pack_into("<I", buf, sec_off + 16, new_raw_size)

        new_size_of_image = ((rsrc_sec.VirtualAddress + rsrc_end_vsize + sec_align - 1) // sec_align) * sec_align
        struct.pack_into("<I", buf, pe.OPTIONAL_HEADER.get_file_offset() + 56, new_size_of_image)
        struct.pack_into("<I", buf, pe.OPTIONAL_HEADER.DATA_DIRECTORY[2].get_file_offset() + 4, rsrc_end_vsize)

    pe2 = pefile.PE(data=bytes(buf), fast_load=True)
    checksum = pe2.generate_checksum()
    struct.pack_into("<I", buf, pe2.OPTIONAL_HEADER.get_file_offset() + 64, checksum)

    with open(dst_mun, "wb") as f:
        f.write(buf)


def generate_app_icon(
    out_ico_path: str,
    src_mun: str = r"C:\Windows\SystemResources\imageres.dll.mun",
    target_rgb: tuple[int, int, int] = (75, 79, 86),
) -> None:
    """Generate a multi-size dark-grey folder .ico from Windows' own Group 3 icon."""
    os.makedirs(os.path.dirname(os.path.abspath(out_ico_path)), exist_ok=True)
    base_img = extract_preview_png(src_mun, 3)
    tinted = recolor_rgba_image(base_img, target_rgb)
    tinted.save(
        out_ico_path,
        format="ICO",
        sizes=[(256, 256), (64, 64), (48, 48), (32, 32), (16, 16)],
    )
