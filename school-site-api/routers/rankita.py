"""Receives articles from Rankita (custom-site integration) into this blog.

Rankita POSTs each article signed as  Rankita-Signature: t=<unix>,v1=<hex HMAC-SHA256(secret, "<t>.<raw body>")>.
Events: test, article.published, article.updated, article.merged, page.published. Test articles are saved as drafts;
the rest are published unless RANKITA_PUBLISH_MODE=draft.
article.merged (several articles on one topic became one): `merge` = {"keeper_url", "redirect_from": [urls]}.
The article replaces the post at keeper_url (its URL, author, date and cover stay); each redirect_from post leaves
the blog index and the sitemap and its URL answers with a 301 to the keeper.
page.published (a service page): `page` = {id, slug, title, meta_title, meta_description, content_markdown, ...},
`article` is null. Saved as a landing page at /api/pages/<slug> (same id = same page and URL), listed in the sitemap.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import os
import time
from datetime import datetime
from urllib.parse import unquote, urlparse

from fastapi import APIRouter, HTTPException, Request

import db
from models import BlogPost
from routers.blog_render import CATEGORY_LABELS

SECRET = os.environ.get("RANKITA_WEBHOOK_SECRET", "")
PUBLISH = os.environ.get("RANKITA_PUBLISH_MODE", "publish") == "publish"
BASE_URL = os.environ.get("BASE_URL", "https://www.bsdcoaching.co.il")

router = APIRouter(prefix="/api", tags=["rankita"])


def _verify(raw: bytes, header: str | None) -> bool:
    if not SECRET or not header:
        return False
    parts = dict(p.split("=", 1) for p in header.split(",") if "=" in p)
    try:
        t = int(parts.get("t", ""))
    except ValueError:
        return False
    if abs(time.time() - t) > 300 or not parts.get("v1"):
        return False
    expected = hmac.new(SECRET.encode(), f"{t}.".encode() + raw, hashlib.sha256).hexdigest()
    return hmac.compare_digest(parts["v1"], expected)


@router.post("/rankita")
async def receive(request: Request):
    raw = await request.body()
    if not _verify(raw, request.headers.get("rankita-signature")):
        raise HTTPException(status_code=401, detail="invalid signature")

    payload = json.loads(raw)
    event, article = payload.get("event"), payload.get("article")
    if event == "test" and not article:
        return {"ok": True, "supports": ["update", "merge", "pages"]}
    if event == "page.published":
        return _page(payload.get("page") or {})
    if not article or not article.get("id") or not article.get("slug"):
        raise HTTPException(status_code=400, detail="missing article")

    if event == "article.merged":
        return _merge(article, payload.get("merge") or {})

    slug = db.rankita_slug(article["id"])
    existing = db.get_post(slug) if slug else None
    if not existing:
        # Never overwrite an article this blog wrote itself that happens to share the slug
        slug = article["slug"]
        if db.get_post(slug):
            slug = f"{slug}-{str(article['id'])[:6]}"

    status = "published" if PUBLISH and event != "test" else "draft"
    content = article.get("content_markdown") or ""
    fields = {
        "title": article["title"],
        "content": content,
        "excerpt": article.get("meta_description") or content[:200],
        "category": article.get("category") if article.get("category") in CATEGORY_LABELS else "coaching",
        "keyword": article.get("keyword") or "",
        "meta_title": article.get("meta_title") or article["title"],
        "meta_description": article.get("meta_description"),
        "cover_image": article.get("cover_image_url"),
        "language": article.get("language") or "he",
        "status": status,
    }
    if existing:
        if existing.status == "published":  # an update never unpublishes or re-dates a live post
            fields["status"] = "published"
        elif status == "published":
            fields["published_at"] = article.get("published_at") or datetime.utcnow().isoformat()
        db.update_post(slug, fields)
    else:
        db.create_post(BlogPost(
            slug=slug,
            word_count=len(content.split()),
            published_at=(article.get("published_at") or datetime.utcnow().isoformat()) if status == "published" else None,
            **fields,
        ))
        db.link_rankita(article["id"], slug)

    published = fields["status"] == "published"
    return {"ok": True, "status": fields["status"], "url": f"{BASE_URL}/api/blog/{slug}" if published else None}


def _slug_of(url: str) -> str:
    return unquote(urlparse(url or "").path).rstrip("/").rsplit("/", 1)[-1]


def _merge(article: dict, merge: dict):
    keeper = _slug_of(merge.get("keeper_url") or "")
    if not keeper:
        raise HTTPException(status_code=400, detail="missing merge.keeper_url")
    content = article.get("content_markdown") or ""
    fields = {
        "title": article["title"],
        "content": content,
        "excerpt": article.get("meta_description") or content[:200],
        "meta_title": article.get("meta_title") or article["title"],
        "meta_description": article.get("meta_description"),
        "cover_image": article.get("cover_image_url"),  # None keeps the keeper's cover
        "status": "published",
    }
    if article.get("category") in CATEGORY_LABELS:
        fields["category"] = article["category"]
    existing = db.get_post(keeper)
    if existing:
        if existing.status != "published":
            fields["published_at"] = existing.published_at or datetime.utcnow().isoformat()
        db.update_post(keeper, fields)
    else:
        db.create_post(BlogPost(
            slug=keeper,
            word_count=len(content.split()),
            published_at=datetime.utcnow().isoformat(),
            keyword=article.get("keyword") or "",
            language=article.get("language") or "he",
            category=fields.pop("category", "coaching"),
            **fields,
        ))
    db.link_rankita(article["id"], keeper)  # later updates of this article land on the keeper
    donors = [s for s in (_slug_of(u) for u in merge.get("redirect_from") or []) if s and s != keeper]
    for s in donors:
        if db.get_post(s):
            db.update_post(s, {"status": "draft"})  # out of the index and the sitemap; the content stays
    db.add_redirects(donors, keeper)
    return {"ok": True, "status": "published", "url": f"{BASE_URL}/api/blog/{keeper}", "redirected": donors}


def _page(page: dict):
    if not page.get("id") or not page.get("slug") or not page.get("title"):
        raise HTTPException(status_code=400, detail="missing page")
    slug = db.save_page({**page, "content": page.get("content_markdown") or ""})
    return {"ok": True, "status": "published", "url": f"{BASE_URL}/api/pages/{slug}"}
