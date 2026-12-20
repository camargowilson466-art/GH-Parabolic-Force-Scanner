# -*- coding: utf-8 -*-
"""Monitor público Binance USD-M aggTrades por WebSocket, solo lectura.

No identifica cuentas ni posiciones (aperturas/cierres). Usa SSL+WebSocket RFC6455
con librería estándar; sin tokens ni clave API. No cambia los cálculos FER.
"""
import base64
import collections
import hashlib
import json
import os
import socket
import ssl
import struct
import threading
import time
from urllib.parse import quote

HOST='fstream.binance.com'
PATH='/market/stream?streams='


def _recv_exact(sock,n,should_stop):
    b=bytearray()
    while len(b)<n:
        if should_stop():raise ConnectionAbortedError('Detenido')
        try:chunk=sock.recv(n-len(b))
        except socket.timeout:continue
        if not chunk:raise ConnectionError('WebSocket desconectado')
        b.extend(chunk)
    return bytes(b)


def _send_frame(sock,opcode,payload=b''):
    """Los frames de cliente DEBEN ir enmascarados."""
    if isinstance(payload,str):payload=payload.encode('utf-8')
    n=len(payload);mask=os.urandom(4)
    header=bytearray([0x80|opcode])
    if n<126:header.append(0x80|n)
    elif n<65536:header.append(0x80|126);header.extend(struct.pack('!H',n))
    else:header.append(0x80|127);header.extend(struct.pack('!Q',n))
    sock.sendall(bytes(header)+mask+bytes(v ^ mask[i%4] for i,v in enumerate(payload)))


def _ws_connect(symbols, topic='aggTrade', path=PATH):
    streams='/'.join(s.lower()+'@'+topic for s in symbols)
    uri=path+quote(streams,safe='/@')
    raw=socket.create_connection((HOST,443),timeout=12)
    try:
        sock=ssl.create_default_context().wrap_socket(raw,server_hostname=HOST)
        sock.settimeout(3)
        key=base64.b64encode(os.urandom(16)).decode('ascii')
        req=(f'GET {uri} HTTP/1.1\r\nHost: {HOST}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
             f'Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\nUser-Agent: ArcanaQuant-v10.4\r\n\r\n')
        sock.sendall(req.encode('ascii'))
        buf=b''
        while b'\r\n\r\n' not in buf:
            chunk=sock.recv(4096)
            if not chunk:raise ConnectionError('Handshake interrumpido')
            buf+=chunk
            if len(buf)>12000:raise ConnectionError('Cabeceras WebSocket demasiado grandes')
        head,left=buf.split(b'\r\n\r\n',1)
        first=head.split(b'\r\n',1)[0]
        if b' 101 ' not in first:raise ConnectionError('Handshake WebSocket '+first.decode('ascii','replace'))
        expected=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest())
        if b'sec-websocket-accept: '+expected.lower() not in head.lower():
            raise ConnectionError('Sec-WebSocket-Accept incorrecto')
        return sock,left
    except Exception:
        try:raw.close()
        except Exception:pass
        raise


class FlowAggregator:
    def __init__(self):
        self.rows={};self.last_published={};self._seen_ids={}

    def ingest(self,event):
        """Retorna registro de 5s si hubo suficiente flujo; no impone identidad."""
        if event.get('e')!='aggTrade':return None
        try:
            sym=str(event['s']).upper();t=int(event.get('T',event.get('E')))
            q=float(event['p'])*float(event['q']);buyer=not event['m']
            price=float(event['p'])
        except (KeyError,TypeError,ValueError):return None
        if q<=0:return None
        agg_id=event.get('a')
        if agg_id is not None:
            try:
                agg_id=int(agg_id)
                if agg_id<=self._seen_ids.get(sym,-1):return None
                self._seen_ids[sym]=agg_id
            except (TypeError,ValueError):pass
        now=int(time.time()*1000)
        if abs(now-t)>30000:return None  # descartamos backlog/stale al reconectar
        row=self.rows.setdefault(sym,collections.deque())
        row.append((t,q,buyer,price))
        cutoff=t-120000
        while row and row[0][0]<cutoff:row.popleft()
        five=[v for v in row if t-5000<v[0]<=t]
        buy=sum(x[1] for x in five if x[2]);sell=sum(x[1] for x in five if not x[2])
        total=buy+sell
        last=self.last_published.get(sym,0)
        if total<8000 or max(buy,sell)/max(total,1)<.6 or t-last<1500:return None
        # Baseline: median 5s no solapados de los 90s anteriores; no inventar si faltan datos.
        from statistics import median
        earlier=[v for v in row if t-95000<=v[0]<=t-5000]
        buckets=collections.defaultdict(float)
        for tm,amount,_,_ in earlier:buckets[(tm//5000)*5000]+=amount
        if len(buckets)>=6:
            baseline=median(buckets.values());multiple=total/max(baseline,1.)
            calibrated=True
        else:multiple=None;calibrated=False
        self.last_published[sym]=t
        return {'symbol':sym,'time_ms':t,'direction':'COMPRA' if buy>=sell else 'VENTA',
                'amount':round(max(buy,sell),2),'total':round(total,2),
                'buy_share':round(100*buy/total,1),'sell_share':round(100*sell/total,1),
                'price':price,'ratio':round(multiple,1) if multiple is not None else None,
                'baseline_ready':calibrated,'window_seconds':5}


class LiveFlows:
    def __init__(self,send):
        self.send=send;self._stop=threading.Event();self._thread=None;self._lock=threading.Lock()
        self._symbols=();self._agg=FlowAggregator();self.status='DETENIDO'

    def start(self):
        if self._thread and self._thread.is_alive():return
        self._stop.clear()
        self._thread=threading.Thread(target=self._run,daemon=True,name='ArcanaQuant-WS-aggTrades')
        self._thread.start()

    def stop(self):
        self._stop.set()

    def set_symbols(self,symbols):
        s=tuple(dict.fromkeys(str(x).upper() for x in symbols if str(x).endswith('USDT')))[:24]
        with self._lock:self._symbols=s

    def _state(self,msg):
        if msg!=self.status:
            self.status=msg
            self.send('flow_status',msg)

    def _run(self):
        attempt=0
        while not self._stop.is_set():
            with self._lock:symbols=self._symbols
            if not symbols:
                self._state('ESPERANDO MONEDAS DEL ESCÁNER')
                self._stop.wait(1.0);continue
            sock=None
            try:
                self._state('CONECTANDO WS · '+str(len(symbols))+' monedas')
                sock,left=_ws_connect(symbols)
                attempt=0;self._state('EN VIVO · '+str(len(symbols))+' monedas · aggTrades')
                data=bytearray(left);fragments=bytearray()
                connected_at=time.monotonic()
                while not self._stop.is_set():
                    with self._lock:current_symbols=self._symbols
                    if time.monotonic()-connected_at>80 or (current_symbols!=symbols and time.monotonic()-connected_at>8):break
                    def more(n):
                        while len(data)<n:
                            try:chunk=sock.recv(8192)
                            except socket.timeout:
                                if self._stop.is_set():raise ConnectionAbortedError('Detenido')
                                continue
                            if not chunk:raise ConnectionError('WebSocket cerrado')
                            data.extend(chunk)
                        out=bytes(data[:n]);del data[:n];return out
                    head=more(2);opcode=head[0]&15;masked=bool(head[1]&128);ln=head[1]&127
                    if ln==126:ln=struct.unpack('!H',more(2))[0]
                    elif ln==127:ln=struct.unpack('!Q',more(8))[0]
                    if ln>5_000_000:raise ValueError('Frame WS excesivo')
                    mask=more(4) if masked else None
                    payload=more(ln)
                    if mask:payload=bytes(v ^ mask[i%4] for i,v in enumerate(payload))
                    if opcode==8:break
                    if opcode==9:_send_frame(sock,10,payload);continue
                    if opcode==10:continue
                    if opcode==1:fragments=bytearray(payload)
                    elif opcode==0:fragments.extend(payload)
                    else:continue
                    if not(head[0]&0x80):continue
                    try:
                        obj=json.loads(fragments.decode('utf-8'))
                        event=obj.get('data',obj)
                        result=self._agg.ingest(event)
                        if result:self.send('flow_event',result)
                    except (UnicodeError,ValueError,KeyError,TypeError):pass
                    fragments.clear()
            except Exception as exc:
                attempt+=1
                self._state('WS SIN DATOS · '+str(exc)[:100])
                self._stop.wait(min(12,2*attempt))
            finally:
                if sock:
                    try:sock.close()
                    except Exception:pass
        self._state('DETENIDO')
