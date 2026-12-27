import crypto from "node:crypto";
import type { IncomingMessage } from "node:http";
import type { Duplex } from "node:stream";

const WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

export interface WsClient {
  id: string;
  sendJson: (data: unknown) => void;
  close: () => void;
}

/** Encode a UTF-8 WebSocket text/control frame (server -> client, unmasked). */
export function encodeWsFrame(payload: Buffer | string, opcode = 0x1): Buffer {
  const body = typeof payload === "string" ? Buffer.from(payload, "utf8") : payload;
  const len = body.length;
  let header: Buffer;

  if (len < 126) {
    header = Buffer.alloc(2);
    header[0] = 0x80 | opcode;
    header[1] = len;
  } else if (len < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x80 | opcode;
    header[1] = 126;
    header.writeUInt16BE(len, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x80 | opcode;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(len), 2);
  }
  return Buffer.concat([header, body]);
}

/** Zero-dependency RFC6455 WebSocket hub for live Web UI streaming. */
export class WebSocketHub {
  private clients: Set<WsClient> = new Set();
  onChange?: (count: number) => void;

  private notify(): void {
    try {
      this.onChange?.(this.clients.size);
    } catch {
      // ignore observer errors
    }
  }

  handleUpgrade(req: IncomingMessage, socket: Duplex): void {
    const key = req.headers["sec-websocket-key"];
    if (!key || Array.isArray(key)) {
      socket.destroy();
      return;
    }

    const accept = crypto
      .createHash("sha1")
      .update(key + WS_GUID)
      .digest("base64");

    socket.write(
      [
        "HTTP/1.1 101 Switching Protocols",
        "Upgrade: websocket",
        "Connection: Upgrade",
        `Sec-WebSocket-Accept: ${accept}`,
        "",
        "",
      ].join("\r\n"),
    );

    const client: WsClient = {
      id: crypto.randomUUID(),
      sendJson: (data: unknown) => {
        if (!socket.destroyed) {
          socket.write(encodeWsFrame(JSON.stringify(data), 0x1));
        }
      },
      close: () => {
        if (!socket.destroyed) {
          socket.write(encodeWsFrame(Buffer.alloc(0), 0x8));
          socket.end();
        }
      },
    };

    this.clients.add(client);
    this.notify();

    let buffer = Buffer.alloc(0);
    socket.on("data", (chunk: Buffer) => {
      buffer = Buffer.concat([buffer, chunk]);
      while (buffer.length >= 2) {
        const b0 = buffer[0];
        const b1 = buffer[1];
        const opcode = b0 & 0x0f;
        const masked = (b1 & 0x80) !== 0;
        let payloadLen = b1 & 0x7f;
        let offset = 2;

        if (payloadLen === 126) {
          if (buffer.length < 4) return;
          payloadLen = buffer.readUInt16BE(2);
          offset = 4;
        } else if (payloadLen === 127) {
          if (buffer.length < 10) return;
          payloadLen = Number(buffer.readBigUInt64BE(2));
          offset = 10;
        }

        const maskLen = masked ? 4 : 0;
        if (buffer.length < offset + maskLen + payloadLen) return;

        const mask = masked ? buffer.subarray(offset, offset + 4) : null;
        offset += maskLen;
        const rawPayload = Buffer.from(buffer.subarray(offset, offset + payloadLen));
        buffer = buffer.subarray(offset + payloadLen);

        if (mask) {
          for (let i = 0; i < rawPayload.length; i++) {
            rawPayload[i] ^= mask[i % 4];
          }
        }

        if (opcode === 0x8) {
          this.clients.delete(client);
          this.notify();
          socket.end();
          return;
        }
        if (opcode === 0x9) {
          socket.write(encodeWsFrame(rawPayload, 0xA)); // Pong
        }
      }
    });

    socket.on("end", () => {
      if (this.clients.delete(client)) this.notify();
      socket.destroy();
    });
    socket.on("close", () => {
      if (this.clients.delete(client)) this.notify();
    });
    socket.on("error", () => {
      if (this.clients.delete(client)) this.notify();
    });
  }

  broadcast(data: unknown): void {
    for (const client of this.clients) {
      try {
        client.sendJson(data);
      } catch {
        if (this.clients.delete(client)) this.notify();
      }
    }
  }

  size(): number {
    return this.clients.size;
  }
}
