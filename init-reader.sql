\getenv reader_password DATABASE_PASSWORD
CREATE ROLE reader LOGIN PASSWORD :'reader_password';
ALTER DATABASE reader OWNER TO reader;
