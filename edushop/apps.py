from django.apps import AppConfig


class EdushopConfig(AppConfig):
    name = 'edushop'

    def ready(self):
        from core.utils import register_file_cleanup
        from edushop.models import Category, Product, Bundle
        register_file_cleanup(Category, ['image'])
        register_file_cleanup(Product,  ['image', 'file'])
        register_file_cleanup(Bundle,   ['image'])

        from django.db.models.signals import post_save, pre_save
        from edushop import engagement
        from edushop.models import ProductVariant
        for model in (Product, ProductVariant):
            pre_save.connect(engagement.watch_stock, sender=model, dispatch_uid=f'stock-watch-{model.__name__}')
            post_save.connect(engagement.stock_saved, sender=model, dispatch_uid=f'stock-saved-{model.__name__}')
