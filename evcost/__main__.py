import argparse
import logging

from . import config, storage
from .collector import Collector
from .web import make_server

ap = argparse.ArgumentParser(prog="evcost")
ap.add_argument("--config", default="/etc/ev-cost/config.toml")
cfg = config.load(ap.parse_args().config)
logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
storage.init(cfg.db_path)
collector = Collector(cfg)
server = make_server(cfg, collector)
collector.start()
logging.getLogger("evcost").info("listening on %s:%s", cfg.host, cfg.port)
server.serve_forever()
