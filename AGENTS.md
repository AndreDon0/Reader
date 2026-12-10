# Rules to use this folder

- Keep this file as readble and small as possible. Try to use less words expressing your meaning.
- If use asked to change something here. Change it only here, in `~/Reader/`. Docker, `/srv/` ... needs user permission.
- If you change anything not related to site or new sourse adding to sites, you need to tell about this changes to user.
- After you done - commit.

## Structure of project

- `migration/` - alembic's folder for db migration.
- `sites/` - core of this project where says how to download from sites. `manhuazhan.py` was created by user and should be used as reference.
- `utils/` - some tools what impove code readbility. I you use something simular in 2 places it make sance to impliment a tool.
- `static/`, `templates/`, `web` and other site ralated files should be changes by rally strong model with development of UI skills.