import uvicorn

from . import config

if __name__ == "__main__":
    uvicorn.run("vitals.main:app", host=config.WEB_HOST, port=config.WEB_PORT,
                proxy_headers=False, access_log=False)
