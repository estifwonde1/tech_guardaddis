"""Small optional HTTP health endpoint for platforms such as Render."""

import asyncio


async def _respond(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    status = "404 Not Found"
    body = b"not found\n"
    try:
        request_line = await asyncio.wait_for(reader.readline(), timeout=5)
        parts = request_line.decode("ascii", errors="replace").strip().split()
        if len(parts) == 3 and parts[0] == "GET" and parts[1].split("?", 1)[0] == "/health":
            status = "200 OK"
            body = b"ok\n"
        # Drain a bounded number of headers so the client can close cleanly.
        for _ in range(100):
            line = await asyncio.wait_for(reader.readline(), timeout=5)
            if line in (b"", b"\r\n", b"\n"):
                break
    except (asyncio.TimeoutError, asyncio.LimitOverrunError):
        status = "400 Bad Request"
        body = b"bad request\n"
    finally:
        writer.write(
            f"HTTP/1.1 {status}\r\n"
            f"Content-Type: text/plain; charset=utf-8\r\n"
            f"Content-Length: {len(body)}\r\n"
            "Connection: close\r\n\r\n".encode("ascii")
            + body
        )
        try:
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()


async def start_health_server(port: int) -> asyncio.AbstractServer:
    """Bind the health endpoint on all interfaces for Render's router."""
    return await asyncio.start_server(_respond, host="0.0.0.0", port=port)
