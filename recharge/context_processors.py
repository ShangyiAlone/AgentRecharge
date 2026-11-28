from django.conf import settings


def customer_contacts(request):
    return {'customer_contacts': settings.CUSTOMER_CONTACTS}
