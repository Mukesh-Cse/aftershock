"""Read-only project pages for the publicly hosted service."""

from functools import lru_cache
from pathlib import Path
from string import Template

from starlette.responses import FileResponse, HTMLResponse


WEB = Path(__file__).with_name('web')
PAGES = {
    '/': ('Home', 'The Kill Switch for AI agents', 'home'),
    '/workflow': ('Workflow', 'Workflow', 'workflow'),
    '/architecture': ('Architecture', 'Architecture', 'architecture'),
    '/docs': ('Documentation', 'Documentation', 'documentation'),
}
PAGE_HEADERS = {
    'Content-Security-Policy': "default-src 'none'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'",
    'Cache-Control': 'no-cache',
}


@lru_cache(maxsize=len(PAGES))
def render_page(path):
    _, title, filename = PAGES[path]
    current = ' aria-current="page"'
    links = ''.join(
        f'<a href="{href}"{current if href == path else ""}>{label}</a>'
        for href, (label, _, _) in PAGES.items() if href != '/'
    )
    body = (WEB / f'{filename}.html').read_text(encoding='utf-8')
    template = Template((WEB / 'site-layout.html').read_text(encoding='utf-8'))
    return template.substitute(title=title, navigation=links, content=body)


def register_public_pages(server):
    async def page(request):
        return HTMLResponse(render_page(request.url.path), headers=PAGE_HEADERS)

    for path in PAGES:
        server.custom_route(path, methods=['GET'])(page)

    @server.custom_route('/home.css', methods=['GET'])
    async def site_styles(request):
        return FileResponse(WEB / 'home.css', media_type='text/css', headers={'Cache-Control': 'no-cache'})
