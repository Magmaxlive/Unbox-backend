from django.db.models.signals import post_delete,post_init,post_save

from apps.blogs.models import Blog
from apps.videos.models import Video
from apps.categories.models import Category

from .revalidate import revalidate_public_site

PUBLISHED = 'published'

CONTENT_TAGS = {
    Video : ['videos','home','categories','sitemap'],
    Blog : ['blogs','home','categories','sitemap']
}

CATEGORY_TAGS = ['categories','videos','blogs','home','sitemap']

def remember_status(sender,instance,**kwargs):
    instance._loaded_status = instance.__dict__.get('status')

def content_saved(sender,instance,**kwargs):
    if PUBLISHED in (instance.status, getattr(instance,'_loaded_status',None)):
        revalidate_public_site(CONTENT_TAGS[sender])
    instance._loaded_status = instance.status

def content_deleted(sender,instance,**kwargs):
    if instance.status == PUBLISHED:
        revalidate_public_site(CONTENT_TAGS[sender])

def category_changed(sender,instance,**kwargs):
    revalidate_public_site(CATEGORY_TAGS)

for model in CONTENT_TAGS:
    post_init.connect(remember_status,sender=model)
    post_save.connect(content_saved,sender=model)
    post_delete.connect(content_deleted,sender=model)

post_save.connect(category_changed,sender=Category)
post_delete.connect(category_changed,sender=Category)


# ── things published content shows that live elsewhere ──
# Remember the value when the row loads; refresh only when it really changed
# and something published shows it.

def _published_tags(blogs, videos):
    tags = set()
    if blogs.filter(status=PUBLISHED).exists():
        tags.update(CONTENT_TAGS[Blog])
    if videos.filter(status=PUBLISHED).exists():
        tags.update(CONTENT_TAGS[Video])
    return sorted(tags)


def remember_name(sender, instance, **kwargs):
    instance._loaded_name = instance.__dict__.get('name')

def user_saved(sender, instance, created, **kwargs):
    """A contributor's name is shown on their published videos and blogs."""
    loaded = getattr(instance, '_loaded_name', None)
    instance._loaded_name = instance.name
    if created or loaded == instance.name:
        return
    tags = _published_tags(Blog.objects.filter(contributor=instance), Video.objects.filter(contributor=instance))
    if tags:
        revalidate_public_site(tags)


def remember_alt_text(sender, instance, **kwargs):
    instance._loaded_alt_text = instance.__dict__.get('alt_text')

def media_saved(sender, instance, created, **kwargs):
    """An image's alt text is shown with the published blogs and videos using it."""
    loaded = getattr(instance, '_loaded_alt_text', None)
    instance._loaded_alt_text = instance.alt_text
    if created or loaded == instance.alt_text:
        return
    tags = _published_tags(Blog.objects.filter(cover_image=instance), Video.objects.filter(thumbnail=instance))
    if tags:
        revalidate_public_site(tags)


def _connect_others():
    from apps.accounts.models import User
    from apps.media_assets.models import Media_asset

    post_init.connect(remember_name, sender=User)
    post_save.connect(user_saved, sender=User)
    post_init.connect(remember_alt_text, sender=Media_asset)
    post_save.connect(media_saved, sender=Media_asset)

_connect_others()
