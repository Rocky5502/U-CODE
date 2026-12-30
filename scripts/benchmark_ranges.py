"""Read a public, pinned source in retryable byte ranges with bounded prefetch."""
from collections import deque
from concurrent.futures import ThreadPoolExecutor
import http.client
import time
from urllib.request import Request, urlopen


def fetch(url,start,stop,size,attempts=15):
    """Return [start,stop), refusing full responses and shifted ranges."""
    header=f'bytes {start}-{stop-1}/{size}'
    request=Request(url,headers={'Range':f'bytes={start}-{stop-1}','Accept-Encoding':'identity'})
    for i in range(attempts):
        try:
            with urlopen(request,timeout=75) as response:
                if response.status!=206 or response.getheader('Content-Range')!=header:
                    raise ValueError('unexpected response range')
                chunk=response.read(stop-start+1)
                if len(chunk)!=stop-start:
                    raise ValueError('incomplete range')
                return chunk
        except (OSError,http.client.HTTPException,ValueError) as e:
            if i+1==attempts:
                raise OSError(f'failed range at {start} ({type(e).__name__})') from None
            if i in (1,5,10):
                print('Retrying offset',start,type(e).__name__,flush=True)
            time.sleep(min(12,1+i))


class Ranges:
    def __init__(self,url,size,workers=3,block=8*1024*1024):
        if workers<1 or workers>8 or block<=0 or size<1:
            raise ValueError('invalid source or reader settings')
        self.url=url
        self.size=size
        self.workers=workers
        self.block=block
        self.cursor=0
        self.pending=deque()
        self.buffer=bytearray()
        self.consumed=0

    def _submit(self):
        if self.cursor>=self.size:
            return
        end=min(self.cursor+self.block,self.size)
        self.pending.append(self.pool.submit(fetch,self.url,self.cursor,end,self.size))
        self.cursor=end

    def __enter__(self):
        self.pool=ThreadPoolExecutor(max_workers=self.workers)
        for _ in range(self.workers):
            self._submit()
        return self

    def read(self,n):
        if n<0:
            raise ValueError('bounded reads only')
        while len(self.buffer)<n and self.pending:
            ready=self.pending.popleft().result()
            self._submit()
            self.buffer.extend(ready)
            self.consumed+=len(ready)
            if self.consumed//(64*1024**2)!=(self.consumed-len(ready))//(64*1024**2):
                print(self.url.split('/')[-1],self.consumed,'of',self.size,flush=True)
        data=bytes(self.buffer[:n])
        del self.buffer[:n]
        return data

    def __exit__(self,*_):
        self.pool.shutdown(wait=True,cancel_futures=True)
