"""Compare the versions of one movie and say which is the best quality.

The judgement uses what Plex has stored about each file, and FFprobe for anything Plex does
not say. Neither can see an upscaled picture or a poor transfer, so every answer comes with
its reason.
"""

import hashlib
import re

import rules

# Roughly how much H.264 each codec's bit is worth. Used only to break a tie.
CODEC_WORTH = {"av1": 2.0, "hevc": 1.6, "vp9": 1.5, "h264": 1.0, "vc1": 0.9}
OLD_CODEC_WORTH = 0.6
CODEC_NAMES = {
    "av1": "AV1",
    "hevc": "HEVC",
    "h264": "H.264",
    "vc1": "VC-1",
    "vp9": "VP9",
    "mpeg2video": "MPEG-2",
    "mpeg4": "MPEG-4",
}
LOSSLESS = {"truehd", "flac", "alac", "mlp"}
AUDIO_NAMES = {
    "truehd": "TrueHD",
    "flac": "FLAC",
    "eac3": "Dolby Digital Plus",
    "ac3": "Dolby Digital",
    "aac": "AAC",
    "opus": "Opus",
    "mp3": "MP3",
}
CHANNELS = {1: "mono", 2: "stereo", 6: "5.1", 7: "6.1", 8: "7.1"}
CLOSE = 1.15  # bitrates within 15 percent count as equal
THREE_D = re.compile(r"(?<![a-z0-9])(3d|h-?sbs|h-?tab|h-?ou)(?![a-z0-9])", re.I)


def whole(value):
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError, OverflowError):
        return 0


def tier(width, height):
    """Lines of the format, allowing for cropped black bars."""
    for lines, wide, tall in ((2160, 3000, 1700), (1080, 1700, 900), (720, 1200, 650)):
        if width >= wide or height >= tall:
            return lines
    return 576 if height > 480 else 480


def audio_facts(stream):
    codec = str(stream.get("codec_name") or "")
    profile = str(stream.get("profile") or "")
    channels = whole(stream.get("channels"))
    lossless = codec in LOSSLESS or codec.startswith("pcm_") or "DTS-HD MA" in profile
    if codec == "dts":
        name = profile.removesuffix(" Atmos") if profile.startswith("DTS") else "DTS"
    elif codec.startswith("pcm_"):
        name = "PCM"
    else:
        name = AUDIO_NAMES.get(codec, codec.upper())
    atmos = " Atmos" if "Atmos" in profile else ""
    layout = CHANNELS.get(channels, f"{channels} channels" if channels else "")
    return {
        "rank": [int(lossless), channels, int(bool(atmos))],
        "label": f"{name}{atmos} {layout}".strip(),
    }


def read(streams, video, container):
    """The facts to save with a measurement."""
    kinds = {str(item.get("side_data_type")) for item in video.get("side_data_list") or []}
    hdr = {"smpte2084": "HDR10", "arib-std-b67": "HLG"}.get(video.get("color_transfer"), "")
    if any("DOVI" in kind for kind in kinds):
        hdr = "Dolby Vision"
    tags = video.get("tags") or {}
    own = next((whole(tags[key]) for key in ("BPS", "BPS-eng") if whole(tags.get(key))), 0)
    tracks = [audio_facts(item) for item in streams if item.get("codec_type") == "audio"]
    return {
        "width": whole(video.get("width")),
        "height": whole(video.get("height")),
        "codec": str(video.get("codec_name") or ""),
        "hdr": hdr,
        "video_rate": whole(video.get("bit_rate")) or own,
        "total_rate": whole(container.get("bit_rate")),
        "audio": max(tracks, key=lambda item: item["rank"], default={"rank": [0], "label": ""}),
    }


def from_plex(media):
    """The same facts from one Media element, or None if Plex has not analysed the file."""
    streams = media.findall("Part/Stream")
    video = next((item for item in streams if item.get("streamType") == "1"), media)
    width = whole(video.get("width")) or whole(media.get("width"))
    height = whole(video.get("height")) or whole(media.get("height"))
    if not width or not height:
        return None
    hdr = {"smpte2084": "HDR10", "arib-std-b67": "HLG"}.get(video.get("colorTrc"), "")
    if video.get("DOVIPresent") == "1":
        hdr = "Dolby Vision"
    tracks = []
    for item in streams:
        if item.get("streamType") != "2":
            continue
        codec, profile = item.get("codec") or "", (item.get("profile") or "").lower()
        if codec == "dca":
            codec = "dts"
            profile = {"ma": "DTS-HD MA", "hra": "DTS-HD HRA", "es": "DTS-ES"}.get(profile, "DTS")
        # Plex has no Atmos field. It appears in the profile or the track's name, if at all.
        names = (item.get("profile"), item.get("title"), item.get("extendedDisplayTitle"))
        if any("atmos" in str(name).lower() for name in names):
            profile += " Atmos"
        if codec == "pcm":
            codec = "pcm_"
        tracks.append(
            audio_facts({"codec_name": codec, "profile": profile, "channels": item.get("channels")})
        )
    return {
        "width": width,
        "height": height,
        "codec": video.get("codec") or media.get("videoCodec") or "",
        "hdr": hdr,
        "video_rate": whole(video.get("bitrate")) * 1000 if video is not media else 0,
        "total_rate": whole(media.get("bitrate")) * 1000,
        "audio": max(tracks, key=lambda item: item["rank"], default={"rank": [0], "label": ""}),
    }


def combine(plex, probed):
    """Plex's facts, with FFprobe's where Plex has none or knows less."""
    if not plex or not probed:
        return plex or probed
    result = {key: plex[key] or probed[key] for key in plex}
    order = ("", "HLG", "HDR10", "Dolby Vision")
    result["hdr"] = max(plex["hdr"], probed["hdr"], key=order.index)
    result["audio"] = max(plex["audio"], probed["audio"], key=lambda item: item["rank"])
    return result


def describe(facts):
    """A short label such as 2160p Dolby Vision HEVC."""
    if not facts or not facts.get("width"):
        return ""
    codec = CODEC_NAMES.get(facts["codec"], facts["codec"].upper())
    parts = (f"{tier(facts['width'], facts['height'])}p", facts["hdr"], codec)
    return " ".join(part for part in parts if part)


def rates(one, two):
    """Bitrates on the same basis, or zeros when they cannot be compared."""
    for key in ("video_rate", "total_rate"):
        if one[key] and two[key]:
            return tuple(
                item[key] * CODEC_WORTH.get(item["codec"], OLD_CODEC_WORTH) for item in (one, two)
            )
    return 0, 0


def compare(one, two):
    """Return (1, reason) if one is better, (-1, reason) if two is, or (0, '')."""

    def result(left, right, reason):
        return (1 if left > right else -1), reason

    lines = [tier(item["width"], item["height"]) for item in (one, two)]
    if lines[0] != lines[1]:
        return result(*lines, "a higher resolution")
    if bool(one["hdr"]) != bool(two["hdr"]):
        return result(bool(one["hdr"]), bool(two["hdr"]), "an HDR picture")
    left, right = rates(one, two)
    if left and max(left, right) / min(left, right) > CLOSE:
        return result(left, right, "a less compressed picture")
    vision = [item["hdr"] == "Dolby Vision" for item in (one, two)]
    if vision[0] != vision[1]:
        return result(*vision, "Dolby Vision")
    if one["audio"]["rank"] != two["audio"]["rank"]:
        return result(one["audio"]["rank"], two["audio"]["rank"], "a better audio track")
    return 0, ""


def signature(rows):
    """Changes when a version is added, removed or replaced."""
    text = "\n".join(sorted(row["identity"] for row in rows))
    return hashlib.sha256(text.encode()).hexdigest()


def group(rows):
    """Versions of the same movie, including copies in different libraries."""
    known = {
        str(row["rating_key"]): str(row["tmdb_id"])
        for row in rows
        if row.get("rating_key") and row.get("tmdb_id")
    }
    movies = {}
    for row in rows:
        plex = str(row.get("rating_key") or "")
        path = rules.files_key(row)
        if not plex or not path:
            continue
        # One file listed in two libraries is one version. Removing it would
        # remove the movie.
        movies.setdefault(known.get(plex) or "plex-" + plex, {}).setdefault(path, row)
    return [list(files.values()) for files in movies.values() if len(files) > 1]


def missing_tracks(best, other):
    found = []
    for key, name in (("audio", "audio"), ("subtitles", "subtitles")):
        extra = set(other.get(key) or []) - set(best.get(key) or []) - {"und"}
        if extra:
            found.append(f"{name} in {', '.join(sorted(extra))}")
    return found


def judge(rows):
    """Rank one movie's versions and say whether a lower one looks safe to remove.

    verdict is 'remove', 'check' (a person has to decide first), 'same' or 'unknown'.
    """
    result = {"rows": rows, "best": None, "lower": [], "cautions": [], "signature": signature(rows)}
    if any(not (row.get("quality") or {}).get("width") for row in rows):
        result["verdict"] = "unknown"
        result["cautions"].append(
            "One version could not be read. Open it for the reason."
            if any(row["status"] in ("FILE_CHECK_ERROR", "PENDING", "NO_MEDIA") for row in rows)
            else "Plex has not given the quality of every version. Run a full scan to read the files."
        )
        return result
    best = rows[0]
    for row in rows[1:]:
        if compare(row["quality"], best["quality"])[0] > 0:
            best = row
    others = [row for row in rows if row is not best]
    outcomes = [(row, *compare(best["quality"], row["quality"])) for row in others]
    result["rows"] = [best, *others]
    result["lower"] = [(row, reason) for row, order, reason in outcomes if order > 0]
    if len(result["lower"]) < len(others):
        result["verdict"] = "same"
        marks = [str(row.get("file_fingerprint", "")).split("|", 1)[-1] for row in rows]
        if len(set(marks)) < len(marks):
            result["cautions"].append(
                "Two of these have the same size and date, so they may be one file seen "
                "twice. Removing one could remove both."
            )
        return result
    result["best"] = best
    cautions = result["cautions"]
    if best["status"] == "SHORT_REVIEW" and not best["validated"]:
        cautions.append(
            f"The highest quality version is too short. It runs "
            f"{rules.length_words(best['actual_minutes'])} and is expected to run "
            f"{rules.length_words(best['expected_minutes'])}, so it may be an incomplete rip. "
            "Keep the other version until you have checked it."
        )
    elif best["status"] in ("PROBE_WARNING_REVIEW", "FILE_CHECK_ERROR") and not best["validated"]:
        cautions.append("The highest quality version had a problem when it was read.")
    if len({str(row.get("title") or "").casefold() for row in rows}) > 1:
        cautions.append("These have different titles. One may be matched to the wrong movie.")
    if len({str(row.get("edition") or "").casefold() for row in rows}) > 1:
        cautions.append("Plex lists these as different editions.")
    if len({bool(THREE_D.search(rules.files_key(row))) for row in rows}) > 1:
        cautions.append("One of these looks like a 3D version.")
    lengths = [row["actual_minutes"] for row in rows]
    if max(lengths) - min(lengths) > 2:
        cautions.append(
            f"The runtimes differ by {max(lengths) - min(lengths):.0f} minutes, so these may "
            "be different cuts, or one may be incomplete."
        )
    for row in others:
        extra = missing_tracks(best, row)
        if extra:
            cautions.append(
                f"The {describe(row['quality'])} version has {' and '.join(extra)}, which the "
                "highest quality version does not."
            )
        high, low = rates(best["quality"], row["quality"])
        if high and low > high * CLOSE:
            cautions.append(
                f"The {describe(best['quality'])} version is more compressed than the "
                f"{describe(row['quality'])} version. Compare the picture before you choose."
            )
    result["verdict"] = "check" if cautions else "remove"
    return result
