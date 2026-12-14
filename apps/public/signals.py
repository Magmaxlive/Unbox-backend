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