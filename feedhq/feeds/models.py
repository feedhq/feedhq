# -*- coding: utf-8 -*-
import base64
import datetime
import hashlib
import json
import random
import socket
import struct
import time

import bleach
from bleach.css_sanitizer import CSSSanitizer
import feedparser.http
import lxml.html
import magic
import pytz
import requests
import structlog
from django.conf import settings
from django.core.cache import cache
from django.core.files.base import ContentFile
from django.urls import reverse
from django.db import models
from django.template.defaultfilters import slugify
from django.utils import timezone
from django.utils.dateparse import parse_datetime
from django.utils.encoding import force_bytes
from django.utils.html import format_html
from html import unescape
from django.utils.translation import gettext_lazy as _
from django_push.subscriber.signals import updated
from feedparser.sanitizer import _HTMLSanitizer
from lxml.etree import ParserError
from model_utils import FieldTracker
from rache import delete_job, schedule_job
from requests.exceptions import ConnectionError
from requests.packages.urllib3.exceptions import DecodeError, LocationParseError
from requests_oauthlib import OAuth1
from http.client import IncompleteRead
from urllib import parse as urlparse
from urlobject import URLObject


from .fields import URLField
from .tasks import ensure_subscribed, store_entries, update_favicon, update_feed
from .utils import (
    epoch_to_utc,
    FAVICON_FETCHER,
    get_job,
    is_feed,
    JobNotFound,
    remove_utm_tags,
    resolve_url,
    USER_AGENT,
)
from .. import es
from ..storage import OverwritingStorage
from ..tasks import enqueue
from ..utils import get_redis_connection

logger = structlog.get_logger(__name__)

feedparser.SANITIZE_HTML = False

COLORS = (
    ("red", _("Red")),
    ("dark-red", _("Dark Red")),
    ("pale-green", _("Pale Green")),
    ("green", _("Green")),
    ("army-green", _("Army Green")),
    ("pale-blue", _("Pale Blue")),
    ("blue", _("Blue")),
    ("dark-blue", _("Dark Blue")),
    ("orange", _("Orange")),
    ("dark-orange", _("Dark Orange")),
    ("black", _("Black")),
    ("gray", _("Gray")),
)


def random_color():
    return random.choice(COLORS)[0]


def timedelta_to_seconds(delta):
    return delta.days * 3600 * 24 + delta.seconds


def enqueue_favicon(url, force_update=False):
    enqueue(
        update_favicon,
        args=[url],
        kwargs={"force_update": force_update},
        queue="favicons",
    )


class Category(models.Model):
    """Used to sort our feeds"""

    name = models.CharField(_("Name"), max_length=1023, db_index=True)
    slug = models.SlugField(_("Slug"), db_index=True)
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("User"),
        related_name="categories",
        on_delete=models.CASCADE,
    )
    # Some day there will be drag'n'drop ordering
    order = models.PositiveIntegerField(blank=True, null=True)

    # Categories have nice cute colors
    color = models.CharField(
        _("Color"), max_length=50, choices=COLORS, default=random_color
    )

    def __str__(self):
        return u"%s" % self.name

    class Meta:
        ordering = ("order", "name", "id")
        verbose_name_plural = "categories"
        unique_together = (
            ("user", "slug"),
            ("user", "name"),
        )

    def get_absolute_url(self):
        return reverse("feeds:category", args=[self.slug])

    def save(self, *args, **kwargs):
        update_slug = kwargs.pop("update_slug", False)
        if not self.slug or update_slug:
            slug = slugify(self.name)
            if not slug:
                slug = "unknown"
            valid = False
            candidate = slug
            num = 1
            while not valid:
                if candidate in ("add", "import"):  # gonna conflict
                    candidate = "{0}-{1}".format(slug, num)
                categories = self.user.categories.filter(slug=candidate)
                if self.pk is not None:
                    categories = categories.exclude(pk=self.pk)
                if categories.exists():
                    candidate = "{0}-{1}".format(slug, num)
                    num += 1
                else:
                    valid = True
            self.slug = candidate
        return super().save(*args, **kwargs)


class UniqueFeedManager(models.Manager):
    def update_feed(
        self,
        url,
        etag=None,
        last_modified=None,
        subscribers=1,
        backoff_factor=1,
        previous_error=None,
        link=None,
        title=None,
        hub=None,
    ):
        url = URLObject(url)
        try:
            domain = url.netloc.without_auth().without_port()
        except TypeError as e:
            logger.info("invalid URL", url=url, exc_info=e)
            self.mute_feed(url, UniqueFeed.PARSE_ERROR)
            return
        # Check if this domain has rate-limiting rules
        ratelimit_key = "ratelimit:{0}".format(domain)
        retry_at = cache.get(ratelimit_key)
        if retry_at:
            retry_in = (epoch_to_utc(retry_at) - timezone.now()).seconds
            schedule_job(url, schedule_in=retry_in, connection=get_redis_connection())
            return

        if subscribers == 1:
            subscribers_text = "1 subscriber"
        else:
            subscribers_text = "{0} subscribers".format(subscribers)

        headers = {
            "User-Agent": USER_AGENT % subscribers_text,
            "Accept": feedparser.http.ACCEPT_HEADER,
        }

        if last_modified:
            headers["If-Modified-Since"] = force_bytes(last_modified)
        if etag:
            headers["If-None-Match"] = force_bytes(etag)
        if last_modified or etag:
            headers["A-IM"] = b"feed"

        if settings.TESTS:
            # Make sure requests.get is properly mocked during tests
            if str(type(requests.get)) != "<class 'unittest.mock.MagicMock'>":
                raise ValueError("Not Mocked")

        auth = None
        if url.auth != (None, None):
            auth = url.auth

        start = datetime.datetime.now()
        error = None
        try:
            response = requests.get(
                str(url.without_auth()),
                headers=headers,
                auth=auth,
                timeout=UniqueFeed.request_timeout(backoff_factor),
            )
        except (
            requests.RequestException,
            socket.timeout,
            socket.error,
            IncompleteRead,
            DecodeError,
        ) as e:
            logger.info("error fetching", url=url, exc_info=e)
            if isinstance(e, IncompleteRead):
                error = UniqueFeed.CONNECTION_ERROR
            elif isinstance(e, DecodeError):
                error = UniqueFeed.DECODE_ERROR
            else:
                error = UniqueFeed.TIMEOUT
            self.backoff_feed(url, error, backoff_factor)
            return
        except LocationParseError as e:
            logger.info("failed to parse URL", url=url, exc_info=e)
            self.mute_feed(url, UniqueFeed.PARSE_ERROR)
            return

        elapsed = (datetime.datetime.now() - start).seconds

        ctype = response.headers.get("Content-Type", None)
        if (
            response.history
            and url != response.url
            and ctype is not None
            and (
                ctype.startswith("application")
                or ctype.startswith("text/xml")
                or ctype.startswith("text/rss")
            )
        ):
            redirection = None
            for index, redirect in enumerate(response.history):
                if redirect.status_code != 301:
                    break
                # Actual redirection is next request's url
                try:
                    redirection = response.history[index + 1].url
                except IndexError:  # next request is final request
                    redirection = response.url

            if redirection is not None and redirection != url:
                self.handle_redirection(url, redirection)

        update = {"last_update": int(time.time())}

        if response.status_code == 410:
            logger.info("feed gone", url=url)
            self.mute_feed(url, UniqueFeed.GONE)
            return

        elif response.status_code in {400, 401, 403, 404, 500, 502, 503, 521}:
            self.backoff_feed(url, str(response.status_code), backoff_factor)
            return

        elif response.status_code == 429:
            # Too Many Requests
            # Prevent next jobs from fetching the URL before retry-after
            retry_in = int(response.headers.get("Retry-After", 60))
            retry_at = timezone.now() + datetime.timedelta(seconds=retry_in)
            cache.set(ratelimit_key, int(retry_at.strftime("%s")), retry_in)
            schedule_job(url, schedule_in=retry_in)
            return

        elif response.status_code not in {200, 204, 226, 304}:
            logger.info(
                "non-standard status code", url=url, status_code=response.status_code
            )

        else:
            # Avoid going back to 1 directly if it isn't safe given the
            # actual response time.
            if previous_error and error is None:
                update["error"] = None
            backoff_factor = min(backoff_factor, self.safe_backoff(elapsed))
            update["backoff_factor"] = backoff_factor

        if response.status_code == 304:
            schedule_job(
                url,
                schedule_in=UniqueFeed.delay(backoff_factor, hub),
                connection=get_redis_connection(),
                **update
            )
            return

        if "etag" in response.headers:
            update["etag"] = response.headers["etag"]
        else:
            update["etag"] = None

        if "last-modified" in response.headers:
            update["modified"] = response.headers["last-modified"]
        else:
            update["modified"] = None

        try:
            if not response.content:
                content = " "  # chardet won't detect encoding on empty strings
            else:
                content = response.content
        except socket.timeout:
            logger.info("timed out", url=url)
            self.backoff_feed(url, UniqueFeed.TIMEOUT, backoff_factor)
            return

        parsed = feedparser.parse(content)

        if not is_feed(parsed):
            self.backoff_feed(url, UniqueFeed.NOT_A_FEED, UniqueFeed.MAX_BACKOFF)
            return

        if "link" in parsed.feed and parsed.feed.link != link:
            update["link"] = parsed.feed.link

        if "title" in parsed.feed and parsed.feed.title != title:
            update["title"] = parsed.feed.title

        if "links" in parsed.feed:
            for link in parsed.feed.links:
                if link.rel == "hub":
                    update["hub"] = link.href
        if "hub" not in update:
            update["hub"] = None
        else:
            subs_key = u"pshb:{0}".format(url)
            enqueued = cache.get(subs_key)
            if not enqueued and not settings.DEBUG:
                cache.set(subs_key, True, 3600 * 24)
                enqueue(ensure_subscribed, args=[url, update["hub"]], queue="low")

        schedule_job(
            url,
            schedule_in=UniqueFeed.delay(
                update.get("backoff_factor", backoff_factor), update["hub"]
            ),
            connection=get_redis_connection(),
            **update
        )

        entries = list(
            filter(None, [self.entry_data(entry, parsed, url)
                          for entry in parsed.entries])
        )
        if len(entries):
            enqueue(store_entries, args=[url, entries], queue="store")

    @classmethod
    def entry_data(cls, entry, parsed, base=None):
        if "link" not in entry:
            return
        base = base or parsed.feed.get('link') or parsed.feed.get('id') or ''

        def absolute(value):
            # Entries may use links relative to the feed URL.
            if value and base and \
                    not urlparse.urlsplit(value).scheme:
                return urlparse.urljoin(base, value)
            return value

        title = entry.title if "title" in entry else u""
        entry_date, date_generated = cls.entry_date(entry)
        link = remove_utm_tags(resolve_url(absolute(entry.link)))
        data = {
            "title": title,
            "link": link,
            "date": entry_date,
            "author": entry.get("author", parsed.get("author", ""))[:1023],
            "guid": absolute(entry.get("id", link)),
            "date_generated": date_generated,
        }
        if not data["guid"]:
            data["guid"] = link
        if not data["guid"]:
            data["guid"] = entry.title
        if not data["guid"]:
            return
        data["guid"] = remove_utm_tags(data["guid"])
        if "description" in entry:
            data["subtitle"] = entry.description
        if "summary" in entry:
            data["subtitle"] = entry.summary
        if "content" in entry:
            data["subtitle"] = ""

            # If there are several types, promote html. text items
            # can be duplicates.
            selected_type = None
            types = set(filter(None, [c.get("type") for c in entry.content]))
            if len(types) > 1 and "text/html" in types:
                selected_type = "text/html"
            for content in entry.content:
                if selected_type is None or content.get("type") == selected_type:
                    data["subtitle"] += content.value
        if "subtitle" in data:
            data["subtitle"] = u"<div>{0}</div>".format(data["subtitle"])
        return data

    @classmethod
    def entry_date(cls, entry):
        date_generated = False
        if "published_parsed" in entry and entry.published_parsed is not None:
            field = entry.published_parsed
        elif "updated_parsed" in entry and entry.updated_parsed is not None:
            field = entry.updated_parsed
        else:
            field = None

        if field is None:
            entry_date = timezone.now()
            date_generated = True
        else:
            entry_date = timezone.make_aware(
                datetime.datetime(*field[:6]),
                pytz.utc,
            )
            # Sometimes entries are published in the future. If they're
            # published, it's probably safe to adjust the date.
            if entry_date > timezone.now():
                entry_date = timezone.now()
        return entry_date, date_generated

    def handle_redirection(self, old_url, new_url):
        logger.info("feed moved", old_url=old_url, new_url=new_url)
        Feed.objects.filter(url=old_url).update(url=new_url)
        unique, created = self.get_or_create(url=new_url)
        if created:
            unique.schedule()
            if not settings.TESTS:
                enqueue_favicon(new_url)
        self.filter(url=old_url).delete()
        delete_job(old_url, connection=get_redis_connection())

    def mute_feed(self, url, reason):
        delete_job(url, connection=get_redis_connection())
        self.filter(url=url).update(muted=True, error=reason)

    def backoff_feed(self, url, error, backoff_factor):
        if backoff_factor == UniqueFeed.MAX_BACKOFF - 1:
            logger.info("reached max backoff factor", url=url, error=error)
        backoff_factor = min(UniqueFeed.MAX_BACKOFF, backoff_factor + 1)
        schedule_job(
            url,
            schedule_in=UniqueFeed.delay(backoff_factor),
            error=error,
            backoff_factor=backoff_factor,
            connection=get_redis_connection(),
        )

    def safe_backoff(self, response_time):
        """
        Returns the backoff factor that should be used to keep the feed
        working given the last response time. Keep a margin. Backoff time
        shouldn't increase, this is only used to avoid returning back to 10s
        if the response took more than that.
        """
        return int((response_time * 1.2) / 10) + 1


class JobDataMixin(object):
    @property
    def job_details(self):
        if hasattr(self, "muted") and self.muted:
            return {}
        if not hasattr(self, "_job_details"):
            self._job_details = get_job(self.url)
        return self._job_details

    @property
    def safe_job_details(self):
        """
        For use in templates -- when raising JobNotFound is not
        acceptable.
        """
        try:
            return self.job_details
        except JobNotFound:
            return

    @property
    def scheduler_data(self):
        return json.dumps(self.job_details, indent=4, sort_keys=True)

    @property
    def next_update(self):
        return epoch_to_utc(self.job_details["schedule_at"])

    @property
    def last_update(self):
        try:
            update = self.job_details.get("last_update")
        except JobNotFound:
            return
        if update is not None:
            return epoch_to_utc(update)

    @property
    def link(self):
        try:
            return self.job_details.get("link", self.url)
        except JobNotFound:
            return self.url


class UniqueFeed(JobDataMixin, models.Model):
    GONE = "gone"
    TIMEOUT = "timeout"
    PARSE_ERROR = "parseerror"
    CONNECTION_ERROR = "connerror"
    DECODE_ERROR = "decodeerror"
    NOT_A_FEED = "notafeed"
    HTTP_400 = "400"
    HTTP_401 = "401"
    HTTP_403 = "403"
    HTTP_404 = "404"
    HTTP_500 = "500"
    HTTP_502 = "502"
    HTTP_503 = "503"
    MUTE_CHOICES = (
        (GONE, "Feed gone (410)"),
        (TIMEOUT, "Feed timed out"),
        (PARSE_ERROR, "Location parse error"),
        (CONNECTION_ERROR, "Connection error"),
        (DECODE_ERROR, "Decoding error"),
        (NOT_A_FEED, "Not a valid RSS/Atom feed"),
        (HTTP_400, "HTTP 400"),
        (HTTP_401, "HTTP 401"),
        (HTTP_403, "HTTP 403"),
        (HTTP_404, "HTTP 404"),
        (HTTP_500, "HTTP 500"),
        (HTTP_502, "HTTP 502"),
        (HTTP_503, "HTTP 503"),
    )
    MUTE_DICT = dict(MUTE_CHOICES)

    url = URLField(_("URL"), unique=True)
    muted = models.BooleanField(_("Muted"), default=False, db_index=True)
    error = models.CharField(
        _("Error"),
        max_length=50,
        null=True,
        blank=True,
        choices=MUTE_CHOICES,
        db_column="muted_reason",
    )

    objects = UniqueFeedManager()

    MAX_BACKOFF = 10  # Approx. 24 hours
    UPDATE_PERIOD = 60  # in minutes
    BACKOFF_EXPONENT = 1.5
    TIMEOUT_BASE = 20
    JOB_ATTRS = [
        "modified",
        "etag",
        "backoff_factor",
        "error",
        "link",
        "title",
        "hub",
        "subscribers",
        "last_update",
    ]

    def __str__(self):
        return u"%s" % self.url

    def truncated_url(self):
        if len(self.url) > 50:
            return self.url[:49] + u"…"
        return self.url

    truncated_url.short_description = _("URL")
    truncated_url.admin_order_field = "url"

    @classmethod
    def request_timeout(cls, backoff_factor):
        return 10 * backoff_factor

    @classmethod
    def delay(cls, backoff_factor, hub=None):
        if hub is not None:
            backoff_factor = max(backoff_factor, 3)
        return datetime.timedelta(
            seconds=60 * cls.UPDATE_PERIOD * backoff_factor ** cls.BACKOFF_EXPONENT
        )

    @property
    def schedule_in(self):
        return (
            self.last_update
            + self.delay(
                self.job_details["backoff_factor"], self.job_details.get("hub")
            )
        ) - timezone.now()

    def schedule(self, schedule_in=None, **job):
        if hasattr(self, "_job_details"):
            del self._job_details
        connection = get_redis_connection()
        kwargs = {
            "subscribers": 1,
            "backoff_factor": 1,
            "last_update": int(time.time()),
        }
        kwargs.update(job)
        if schedule_in is None:
            try:
                for attr in self.JOB_ATTRS:
                    if attr in self.job_details:
                        kwargs[attr] = self.job_details[attr]
                schedule_in = self.schedule_in
            except JobNotFound:
                schedule_in = self.delay(kwargs["backoff_factor"])
        schedule_job(self.url, schedule_in=schedule_in, connection=connection, **kwargs)


class Feed(JobDataMixin, models.Model):
    """A URL and some extra stuff"""

    name = models.CharField(_("Name"), max_length=1023)
    url = URLField(_("URL"), db_index=True)
    category = models.ForeignKey(
        Category,
        verbose_name=_("Category"),
        related_name="feeds",
        help_text=_('<a href="/category/add/">Add a category</a>'),
        null=True,
        blank=True,
        on_delete=models.CASCADE,
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=_("User"),
        related_name="feeds",
        on_delete=models.CASCADE,
    )
    favicon = models.ImageField(
        _("Favicon"),
        upload_to="favicons",
        null=True,
        blank=True,
        storage=OverwritingStorage(),
    )
    img_safe = models.BooleanField(_("Display images by default"), default=False)

    tracker = FieldTracker()

    def __str__(self):
        return u"%s" % self.name

    class Meta:
        ordering = ("name",)

    def get_absolute_url(self):
        return reverse("feeds:feed", args=[self.pk])

    def save(self, *args, **kwargs):
        feed_created = self.pk is None
        super().save(*args, **kwargs)
        unique, created = UniqueFeed.objects.get_or_create(url=self.url)
        if feed_created or created:
            try:
                details = self.job_details
            except JobNotFound:
                details = {}
            enqueue(
                update_feed,
                kwargs={
                    "url": self.url,
                    "subscribers": details.get("subscribers", 1),
                    "backoff_factor": details.get("backoff_factor", 1),
                    "error": details.get("error"),
                    "link": details.get("link"),
                    "title": details.get("title"),
                    "hub": details.get("hub"),
                },
                queue="high",
                timeout=20,
            )
            if not settings.TESTS:
                enqueue_favicon(unique.url)

    @property
    def media_safe(self):
        return self.img_safe

    def favicon_img(self):
        if not self.favicon:
            return ""
        return format_html('<img src="{0}" width="16" height="16" />', self.favicon.url)

    @property
    def color(self):
        md = hashlib.md5()
        md.update(self.url.encode("utf-8"))
        index = int(md.hexdigest()[0], 16)
        index = index * len(COLORS) // 16
        return COLORS[index][0]

    def error_display(self):
        if self.muted:
            key = self.error
        else:
            key = str(self.job_details["error"])
        return UniqueFeed.MUTE_DICT.get(key, _("Error"))


class EntryManager(models.Manager):
    def unread(self):
        return self.filter(read=False).count()


class BaseEntry(object):
    ELEMENTS = (
        _HTMLSanitizer.acceptable_elements
        | _HTMLSanitizer.mathml_elements
        | _HTMLSanitizer.svg_elements
        | set(["iframe", "object", "embed", "script"])
    ) - set(["font"])
    ATTRIBUTES = (
        _HTMLSanitizer.acceptable_attributes
        | _HTMLSanitizer.mathml_attributes
        | _HTMLSanitizer.svg_attributes
    ) - set(["id", "class"])
    CSS_PROPERTIES = _HTMLSanitizer.acceptable_css_properties
    CSS_SANITIZER = CSSSanitizer(
        allowed_css_properties=CSS_PROPERTIES)

    @property
    def hex_pk(self):
        value = hex(struct.unpack("L", struct.pack("l", self.pk))[0])
        if value.endswith("L"):
            value = value[:-1]
        return value[2:].zfill(16)

    @property
    def base64_url(self):
        return base64.b64encode(self.link.encode("utf-8"))

    @property
    def content(self):
        if not hasattr(self, "_content"):
            if self.subtitle:
                xml = lxml.html.fromstring(self.subtitle)
                try:
                    xml.make_links_absolute(self.feed.url)
                except ValueError as e:
                    if e.args[0] != "Invalid IPv6 URL":
                        raise
                self._content = lxml.html.tostring(xml).decode("utf-8")
            else:
                self._content = self.subtitle
        return self._content

    def sanitized_title(self):
        if self.title:
            return unescape(bleach.clean(self.title, tags=[], strip=True))
        return _("(No title)")

    def sanitized_content(self):
        return bleach.clean(
            self.content,
            tags=self.ELEMENTS,
            attributes=list(self.ATTRIBUTES),
            css_sanitizer=self.CSS_SANITIZER,
            strip=True,
        )

    def sanitized_nomedia_content(self):
        return bleach.clean(
            self.content,
            tags=self.ELEMENTS
            - set(
                [
                    "img",
                    "audio",
                    "video",
                    "iframe",
                    "object",
                    "embed",
                    "script",
                    "source",
                ]
            ),
            attributes=list(self.ATTRIBUTES),
            css_sanitizer=self.CSS_SANITIZER,
            strip=True,
        )

    def get_absolute_url(self):
        return reverse("feeds:item", args=[self.pk])

    def link_domain(self):
        return urlparse.urlparse(self.link).netloc

    def read_later_domain(self):
        netloc = urlparse.urlparse(self.read_later_url).netloc
        return netloc.replace("www.", "")

    def tweet(self):
        return u"{title} — {link}".format(title=self.title, link=self.link)

    def read_later(self):
        """Adds this item to the user's read list"""
        user = self.user
        if not user.read_later:
            return
        url = getattr(self, "add_to_%s" % self.user.read_later)()
        if url is None:
            return
        self.update(read_later_url=url)

    def add_to_readitlater(self):
        url = "https://readitlaterlist.com/v2/add"
        data = json.loads(self.user.read_later_credentials)
        data.update(
            {
                "apikey": settings.API_KEYS["readitlater"],
                "url": self.link,
                "title": self.title,
            }
        )
        # The readitlater API doesn't return anything back
        requests.post(url, data=data)

    def add_to_pocket(self):
        url = "https://getpocket.com/v3/add"
        data = json.loads(self.user.read_later_credentials)
        data.update(
            {
                "consumer_key": settings.POCKET_CONSUMER_KEY,
                "url": self.link,
            }
        )
        response = requests.post(
            url, data=json.dumps(data), headers={"Content-Type": "application/json"}
        )
        url = "https://getpocket.com/a/read/{0}".format(
            response.json()["item"]["item_id"]
        )
        return url

    def add_to_instapaper(self):
        url = "https://www.instapaper.com/api/1/bookmarks/add"
        auth = self.oauth_client("instapaper")
        response = requests.post(url, auth=auth, data={"url": self.link})
        url = "https://www.instapaper.com/read/%s"
        url = url % response.json()[0]["bookmark_id"]
        return url

    def oauth_client(self, service):
        service_settings = getattr(settings, service.upper())
        creds = json.loads(self.user.read_later_credentials)
        auth = OAuth1(
            service_settings["CONSUMER_KEY"],
            service_settings["CONSUMER_SECRET"],
            creds["oauth_token"],
            creds["oauth_token_secret"],
        )
        return auth


class Entry(BaseEntry, models.Model):
    """An entry is a cached feed item"""

    feed = models.ForeignKey(
        Feed,
        verbose_name=_("Feed"),
        null=True,
        blank=True,
        related_name="entries",
        on_delete=models.CASCADE,
    )
    title = models.CharField(_("Title"), max_length=255)
    subtitle = models.TextField(_("Abstract"))
    link = URLField(_("URL"), db_index=True)
    author = models.CharField(_("Author"), max_length=1023, blank=True)
    date = models.DateTimeField(_("Date"), db_index=True)
    guid = URLField(_("GUID"), db_index=True, blank=True)
    # The User FK is redundant but this may be better for performance and if
    # want to allow user input.
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        verbose_name=(_("User")),
        related_name="entries",
        on_delete=models.CASCADE,
    )
    # Mark something as read or unread
    read = models.BooleanField(_("Read"), default=False, db_index=True)
    # Read later: store the URL
    read_later_url = URLField(_("Read later URL"), blank=True)
    starred = models.BooleanField(_("Starred"), default=False, db_index=True)
    broadcast = models.BooleanField(_("Broadcast"), default=False, db_index=True)

    objects = EntryManager()

    class Meta:
        # Display most recent entries first
        ordering = ("-date", "-id")
        verbose_name_plural = "entries"
        indexes = [
            models.Index(fields=["user", "date"]),
            models.Index(fields=["user", "read"]),
            models.Index(fields=["user", "starred"]),
            models.Index(fields=["user", "broadcast"]),
        ]

    def __str__(self):
        return u"%s" % self.title

    def serialize(self):
        data = {
            "_type": "entries",
            "_id": self.pk,
            "id": self.pk,
            "timestamp": self.date,
            "title": self.title,
            "raw_title": self.title,
            "author": self.author,
            "content": self.subtitle,
            "link": self.link,
            "guid": self.guid or self.link or self.title,
            "read": self.read,
            "read_later_url": self.read_later_url,
            "starred": self.starred,
            "broadcast": self.broadcast,
            "tags": [],
        }
        if self.user_id:
            data["user"] = self.user_id
        if self.feed_id:
            data["feed"] = self.feed_id
        if self.feed and self.feed.category_id:
            data["category"] = self.feed.category_id
        return data

    def index(self):
        name = es.user_alias(self.user_id)
        data = es.client.index(
            name,
            doc_type="entries",
            body=self.serialize(),
            id=self.pk,
            params={"refresh": True},
        )
        data["_source"] = self.serialize()
        data["_id"] = int(data["_id"])
        return EsEntry(data)


class EsEntry(BaseEntry):
    __slots__ = (
        "feed",
        "category",
        "guid",
        "tags",
        "read",
        "timestamp",
        "author",
        "broadcast",
        "date",
        "link",
        "title",
        "starred",
        "read_later_url",
        "pk",
        "subtitle",
        "_content",
        "user",
    )

    def __repr__(self):
        return "<{0}: {1}>".format(self.__class__.__name__, self.pk)

    def __init__(self, entry):
        if isinstance(entry["_id"], str):
            assert entry["_id"].isdigit()
            entry["_id"] = int(entry["_id"])

        self.pk = entry["_id"]
        self.subtitle = entry["_source"].pop("content", None)
        for key, value in entry["_source"].items():
            setattr(self, key, value)
        if hasattr(self, "timestamp"):
            if isinstance(self.timestamp, str):
                date = parse_datetime(self.timestamp)
            else:
                date = self.timestamp
            self.date = date

    def __str__(self):
        return u"%s" % self.title

    def update(self, refresh=False, **attrs):
        for key, value in attrs.items():
            setattr(self, key, value)
        es.client.update(
            es.user_alias(self.user.pk),
            doc_type="entries",
            id=self.pk,
            body={"doc": attrs},
            params={"refresh": refresh},
        )

    def delete(self):
        es.client.delete(es.user_alias(self.user.pk), doc_type="entries", id=self.pk)


def pubsubhubbub_update(notification, request, links, **kwargs):
    url = None
    # Try the header links first
    if links is not None:
        for link in links:
            if link["rel"] == "self":
                url = link["url"]
                break

    notification = feedparser.parse(notification)

    # Fallback to feed links if no header link found
    if url is None:
        for link in notification.feed.get("links", []):
            if link["rel"] == "self":
                url = link["href"]
                break

    if url is None:
        return

    entries = list(
        filter(
            None,
            [
                UniqueFeedManager.entry_data(entry, notification)
                for entry in notification.entries
            ],
        )
    )
    if len(entries):
        enqueue(store_entries, args=[url, entries], queue="store")


updated.connect(pubsubhubbub_update)


class FaviconManager(models.Manager):
    def update_favicon(self, url, force_update=False):
        if not url:
            return
        if not url.startswith("http"):
            return
        favicon, created = self.get_or_create(url=url)
        feeds = Feed.objects.filter(url=url, favicon="")
        if (not created and not force_update) and favicon.favicon:
            # Still, add to existing
            favicon_urls = list(
                self.filter(url=url)
                .exclude(favicon="")
                .values_list("favicon", flat=True)
            )
            if not favicon_urls:
                return favicon

            if not feeds.exists():
                return

            feeds.update(favicon=favicon_urls[0])
            return favicon

        ua = {"User-Agent": FAVICON_FETCHER}

        try:
            link = get_job(url).get("link")
        except JobNotFound:
            link = cache.get(u"feed_link:{0}".format(url))

        if link is None:
            # TODO maybe re-fetch feed
            return favicon

        icon_file = None
        icon_type = None
        # Get /favicon.ico and fall back to page fetching + parsing.
        parsed = list(urlparse.urlparse(link))
        icon_path = "{}://{}/favicon.ico".format(parsed[0], parsed[1])

        try:
            response = requests.get(icon_path, headers=ua, timeout=10)
        except (
            requests.RequestException,
            LocationParseError,
            socket.timeout,
            DecodeError,
            ConnectionError,
        ):
            pass
        else:
            if response.status_code == 200:
                icon_file = ContentFile(response.content)
                icon_type = magic.from_buffer(response.content)

        if icon_file is None:
            try:
                page = requests.get(link, headers=ua, timeout=10).content
            except (
                requests.RequestException,
                LocationParseError,
                socket.timeout,
                DecodeError,
                ConnectionError,
            ):
                return favicon
            if not page:
                return favicon

            try:
                if isinstance(page, str):
                    page = page.encode("utf-8")
                icon_path = lxml.html.fromstring(page.lower()).xpath(
                    '//link[@rel="icon" or @rel="shortcut icon"]/@href'
                )
            except ParserError:
                return favicon

            if not icon_path:
                parsed[2] = "/favicon.ico"  # 'path' element
                icon_path = [urlparse.urlunparse(parsed)]
            if not icon_path[0].startswith("http"):
                parsed[2] = icon_path[0]
                parsed[3] = parsed[4] = parsed[5] = ""
                icon_path = [urlparse.urlunparse(parsed)]
            try:
                response = requests.get(icon_path[0], headers=ua, timeout=10)
            except requests.RequestException:
                return favicon
            if response.status_code != 200:
                return favicon

            icon_file = ContentFile(response.content)
            icon_type = magic.from_buffer(response.content)

        if icon_file is None:
            return favicon

        if "PNG" in icon_type:
            ext = "png"
        elif "MS Windows icon" in icon_type or "Claris clip art" in icon_type:
            ext = "ico"
        elif "GIF" in icon_type:
            ext = "gif"
        elif "JPEG" in icon_type:
            ext = "jpg"
        elif "PC bitmap" in icon_type:
            ext = "bmp"
        elif "TIFF" in icon_type:
            ext = "tiff"
        elif icon_type == "data":
            ext = "ico"
        elif (
            "HTML" in icon_type
            or icon_type == "empty"
            or "Photoshop" in icon_type
            or "ASCII" in icon_type
            or "XML" in icon_type
            or "Unicode text" in icon_type
            or "SGML" in icon_type
            or "PHP" in icon_type
            or "very short file" in icon_type
            or "gzip compressed data" in icon_type
            or "ISO-8859 text" in icon_type
            or "Lotus" in icon_type
            or "SVG" in icon_type
            or "Sendmail frozen" in icon_type
            or "GLS_BINARY_LSB_FIRST" in icon_type
            or "PDF" in icon_type
            or "PCX" in icon_type
        ):
            logger.info("ignored content type", link=link, icon_type=icon_type)
            return favicon
        else:
            logger.info("unknown content type", link=link, icon_type=icon_type)
            favicon.delete()
            return

        filename = "%s.%s" % (urlparse.urlparse(favicon.url).netloc, ext)
        favicon.favicon.save(filename, icon_file)

        for feed in feeds:
            feed.favicon.save(filename, icon_file)
        return favicon


class Favicon(models.Model):
    url = URLField(_("URL"), db_index=True, unique=True)
    favicon = models.FileField(
        upload_to="favicons", blank=True, storage=OverwritingStorage()
    )

    objects = FaviconManager()

    def __str__(self):
        return u"Favicon for %s" % self.url

    def favicon_img(self):
        if not self.favicon:
            return "(None)"
        return '<img src="%s">' % self.favicon.url

    favicon_img.allow_tags = True
