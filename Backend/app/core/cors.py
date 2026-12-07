from fastapi.middleware.cors import CORSMiddleware


class ApiCORSMiddleware(CORSMiddleware):
    """Leave the Socket.IO transport's CORS headers and origin checks to Engine.IO."""

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] == "http" and (path == "/socket.io" or path.startswith("/socket.io/")):
            # Both layers emit Access-Control-Allow-Origin for polling. Browsers
            # reject the combined value even when both list the same origin.
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)
