"""Isolated photo library for the multiplayer browser test."""
import sqlalchemy as sa
from app import schema as model

import os
import socket
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

import uvicorn
from PIL import Image, ImageDraw

from postgres_fixture import fixture_sql, postgres_schema


def serve(port=0):
    with postgres_schema(), TemporaryDirectory(dir='/tmp/gallery-faces', prefix='room-') as directory:
        os.environ.update(DATA_DIR=directory, IMPORT_DIR=str(Path(directory) / 'imports'), ADMIN_PASSWORD='test-password',
                          REQUEST_RATE_PER_SECOND='50')
        from app import db, game_rooms
        from app.main import app
        from test_face_game import game_photo, seed

        db.init()
        with db.connect(True) as conn:
            identifier = seed(conn)
            conn.executemany(sa.insert(model.Group), [dict(id=id, name=name, color=color) for id, name, color in [(1, '一组', '#245ec7'), (2, '二组', '#8b4c18'), (3, '其他', None)]])
            conn.executemany(sa.insert(model.PersonGroup), [dict(person_id=person_id, group_id=group_id) for person_id, group_id in [(1, 1), (2, 1), (2, 2), (3, 2), (4, 3)]])
            images = [identifier]
            if os.environ.get('FIXTURE_DATE_RANGE') == '1':
                images.append(game_photo(conn, date='2026-01-10T12:00:00Z'))
            fixture_sql(conn, "UPDATE faces SET box=ARRAY[10,10,40,30]")
        image = Image.new('RGB', (100, 100), '#dfdfdf')
        ImageDraw.Draw(image).rectangle((10, 10, 49, 39), fill='#3167aa')
        for identifier in images:
            image.save(db.DATA / 'images' / f'{identifier}.jpg')

        class RoomFixtureServer(uvicorn.Server):
            async def shutdown(self, sockets=None):
                for room in game_rooms.rooms.values():
                    room.event.set()
                await super().shutdown(sockets)

        with socket.socket() as listener:
            listener.bind(('127.0.0.1', port))
            print(f'ROOM_ORIGIN=http://127.0.0.1:{listener.getsockname()[1]}', flush=True)
            RoomFixtureServer(uvicorn.Config(app, access_log=False, log_level='error')).run(sockets=[listener])


if __name__ == '__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=0)
    serve(parser.parse_args().port)
