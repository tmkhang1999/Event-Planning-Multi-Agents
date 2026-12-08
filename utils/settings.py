import os
import urllib.parse
from langchain_community.utilities import SQLDatabase
from utils.config import ConfigManager
from utils.db_engine import make_engine

# Set up config
config_path = os.path.join(os.path.dirname(__file__), "config.yml")
config_manager = ConfigManager(config_path)

# Connect to the host database. The app only reads it, so PLANZ_USER should be a MySQL user with SELECT only.
# make_engine also sets every connection to read-only with a time limit (utils/db_engine.py).
planz_db_info = config_manager.get("planz_db")
encoded_password = urllib.parse.quote_plus(planz_db_info["password"])
url = f"mysql+pymysql://{planz_db_info['user']}:{encoded_password}@{planz_db_info['host']}:{planz_db_info['port']}/{planz_db_info['database']}"
# sample_rows_in_table_info=0: the first rows of a table belong to whichever project comes first; the chat
# builds its own sample rows, limited to the project it is about.
planz_db = SQLDatabase(make_engine(url), include_tables=planz_db_info["tables"], sample_rows_in_table_info=0)
print("Successfully connect to PlanZ database")
