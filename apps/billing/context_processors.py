from apps.billing import services


def billing(request):
    st = getattr(request, "billing", None)
    member = getattr(request, "member", None)
    if not st or not member:
        return {}
    show = st.code in (services.GRACE, services.EXPIRED) or (st.code in (services.TRIALING, services.ACTIVE) and st.days_left <= 7)
    return {"billing": st, "billing_banner": show and member.is_manager and not request.path.startswith("/billing/")}
