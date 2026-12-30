import audit_views
import inventory
import job_store
import locate
import preferences
import quality
import web
from fastapi import Depends, HTTPException, Request
from fastapi.responses import RedirectResponse
from labels import GAPS, result_mark
from web import text

HEADINGS = {
    "remove": "Lower quality copy found",
    "check": "Check before removing anything",
    "same": "No single best version",
    "unknown": "Not compared yet",
}
ORDER = list(HEADINGS)


def size_words(size):
    size = quality.whole(size)
    if not size:
        return "—"
    return f"{size / 1e9:.1f} GB" if size >= 1e8 else f"{size / 1e6:.1f} MB"


def rate_words(facts):
    rate = facts.get("video_rate") or facts.get("total_rate")
    return f"{rate / 1e6:.1f} Mbps" if rate else "—"


def kept():
    with job_store.connect() as db:
        rows = db.execute("SELECT key FROM kv WHERE key LIKE 'keep:%'").fetchall()
    return {row["key"].removeprefix("keep:") for row in rows}


def movies(rows):
    found = [quality.judge(rows) for rows in quality.group(rows)]
    found.sort(
        key=lambda item: (ORDER.index(item["verdict"]), audit_views.title_key(item["rows"][0]))
    )
    return found


def folder_links(row, server):
    """One link for each folder that holds a part of this version."""
    files = quality.rules.files_key(row).split(" | ")
    links = dict.fromkeys(filter(None, (locate.folder_link(name, *server) for name in files)))
    return "".join(
        f'<a class="folder" href="{text(link)}" target="_blank" rel="noreferrer noopener">'
        "Open folder</a>"
        for link in links
    )


def result_cell(row, limits):
    expected = row.get("expected_minutes")
    detail = ""
    if row["status"] in GAPS and expected:
        clock, minutes = quality.rules.length_words(expected).split(" ", 1)
        minutes = minutes.replace(" ", "&nbsp;")
        detail = f'<span class="sub">Expected&nbsp;{clock} {minutes}</span>'
    return f"<td>{result_mark(row, limits)}{detail}</td></tr>"


def version_row(item, row, limits, server):
    facts = row.get("quality") or {}
    lower = next((reason for other, reason in item["lower"] if other is row), "")
    if row is item["best"]:
        mark = '<span class="pill best">Highest quality</span>'
    elif lower:
        mark = (
            f'<span class="pill">Lower quality</span><span class="sub">The best has {lower}</span>'
        )
    else:
        mark = "—"
    label = quality.describe(facts) or row.get("video") or "Unknown"
    names = " | ".join((row.get("edition") or "", row.get("library") or "")).strip(" |")
    path = quality.rules.files_key(row).replace(" | ", "\n")
    return (
        f'<tr><td class="title-cell"><a href="/item/{row["identity"]}"><strong>{text(label)}'
        f'</strong></a><span class="sub">{text(names)}</span><pre>{text(path)}</pre>{folder_links(row, server)}</td>'
        f"<td>{mark}</td>"
        f'<td data-label="Audio">{text((facts.get("audio") or {}).get("label") or "—")}</td>'
        f'<td class="num" data-label="Bitrate">{rate_words(facts)}</td>'
        f'<td class="num" data-label="File size">{size_words(row.get("bytes"))}</td>'
        + audit_views.duration_cell(row.get("actual_minutes"), "Measured")
        + result_cell(row, limits)
    )


def movie_card(item, is_kept, limits, server):
    first = item["rows"][0]
    lines = list(item["cautions"])
    if item["verdict"] == "remove":
        size = sum(quality.whole(row.get("bytes")) for row, _reason in item["lower"])
        count = len(item["lower"])
        lines.append(
            f"Removing the lower quality {'version' if count == 1 else 'versions'} would free "
            f"{size_words(size)}."
        )
    notes = "".join(f"<li>{text(line)}</li>" for line in lines)
    checked = " checked" if is_kept else ""
    return (
        f'<section class="movie" id="m{item["signature"][:16]}"><div class="movie-head"><div>'
        f"<h2>{text(first.get('title') or 'Untitled')} "
        f'<span class="sub">{text(first.get("year"))}</span></h2>'
        f'<p class="verdict {item["verdict"]}">{HEADINGS[item["verdict"]]}</p></div>'
        f'<form class="row-action" method="post" action="/duplicates/keep">{web.csrf_field()}'
        f'<input type="hidden" name="signature" value="{item["signature"]}">'
        '<input type="hidden" name="keep" value="0"><label class="check">'
        f'<input type="checkbox" name="keep" value="1"{checked} data-submit> Keep all versions'
        '</label><noscript><button class="quiet" type="submit">Save</button></noscript></form>'
        f"</div><ul>{notes}</ul>"
        '<div class="table-wrap"><table><thead><tr><th>Version</th><th>Quality</th><th>Audio</th>'
        '<th class="num">Bitrate</th><th class="num">File size</th><th class="num">Measured</th>'
        "<th>Result</th></tr></thead><tbody>"
        + "".join(version_row(item, row, limits, server) for row in item["rows"])
        + "</tbody></table></div></section>"
    )


def install(app):
    @app.get("/duplicates")
    def duplicates_page(request: Request):
        job, rows = inventory.load()
        server = locate.server(request.url.hostname)
        remove = "remove a file in Plex or on the server"
        if all(server):
            remove = "select Open folder and delete the file in Unraid"
        heading = (
            '<h1>Duplicates</h1><p class="finding">Movies you have in more than one version, with '
            f"the highest quality one marked. RipAudit cannot change your media, so {remove}, "
            "then scan again.</p>"
        )
        if job is None:
            return web.page(heading + '<p class="empty">No full scan has completed yet.</p>')
        done = kept()
        found = movies(rows)
        show = request.query_params.get("show_kept") == "1"
        hidden = sum(item["signature"] in done for item in found)
        shown = [item for item in found if show or item["signature"] not in done]
        ready = [item for item in shown if item["verdict"] == "remove"]
        space = sum(quality.whole(row.get("bytes")) for item in ready for row, _r in item["lower"])
        if found and locate.on_unraid() and not all(server):
            heading += (
                '<p class="meta">To get a link to each folder, enter the '
                '<a href="/settings#files">media folder on Unraid</a>.</p>'
            )
        content = heading + '<div class="counts">'
        for label, value in (
            ("Movies with extra versions", len(shown)),
            ("Lower quality copy found", len(ready)),
            ("Space those copies use", size_words(space) if space else "0 GB"),
        ):
            content += (
                f'<div class="count"><small>{label}</small><span class="num">{value}</span></div>'
            )
        content += "</div>"
        if hidden:
            link, verb = ("/duplicates", "Hide") if show else ("/duplicates?show_kept=1", "Show")
            noun = "movie" if hidden == 1 else "movies"
            content += (
                f'<p class="meta"><a href="{link}">{verb} {hidden} {noun} where you keep all '
                "versions</a></p>"
            )
        if not shown:
            content += '<p class="empty">No movies with extra versions in this view.</p>'
        limits = preferences.load()["thresholds"]
        content += "".join(
            movie_card(item, item["signature"] in done, limits, server) for item in shown
        )
        if shown:
            content += (
                '<p class="finding">Quality is judged by resolution, then HDR, then compression, '
                "then audio. The details come from Plex. They cannot reveal an upscaled picture.</p>"
            )
        return web.page(content)

    @app.post("/duplicates/keep")
    def keep_versions(fields=Depends(web.signed_form)):
        wanted = fields.get("signature")
        if wanted not in {item["signature"] for item in movies(inventory.load()[1])}:
            raise HTTPException(status_code=404, detail="These versions changed. Reload the page.")
        if fields.get("keep") == "1":
            job_store.put("keep:" + wanted, True)
        else:
            with job_store.connect() as db:
                db.execute("DELETE FROM kv WHERE key=?", ("keep:" + wanted,))
        return RedirectResponse("/duplicates", status_code=303)
