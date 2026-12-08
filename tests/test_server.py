import base64
import os
from pathlib import Path
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
scratch = tempfile.TemporaryDirectory(prefix='caption-server-test-', dir=os.environ.get('CAPTION_TEST_TMP'))
os.environ['CAPTION_DATA_DIR'] = scratch.name
os.environ['CAPTION_PASSWORD'] = 'test-only-password-never-deployed'
import httpx2 as httpx
from server import app, access_password


class PrivateServerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.client = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://studio.example')

    async def asyncTearDown(self):
        await self.client.aclose()

    def auth(self):
        return {'Authorization':'Basic '+base64.b64encode(('admin:'+access_password()).encode()).decode()}

    async def test_health_public_but_project_and_media_routes_protected(self):
        self.assertEqual((await self.client.get('/api/health')).status_code, 200)
        for path in ['/', '/api/projects', '/static/app.js', '/cache/example.png', '/api/projects/'+'a'*32+'/media']:
            response = await self.client.get(path)
            self.assertEqual(response.status_code, 401, path)
            self.assertIn('Basic', response.headers['www-authenticate'])

    async def test_authenticated_interface_and_projects(self):
        self.assertEqual((await self.client.get('/', headers=self.auth())).status_code, 200)
        response = await self.client.get('/api/projects', headers=self.auth())
        self.assertEqual(response.json(), [])
        self.assertEqual(response.headers['cache-control'], 'no-store')

    async def test_invalid_and_malformed_passwords_denied(self):
        for value in ['Basic invalid!', 'Basic '+base64.b64encode(b'admin:wrong').decode(), 'Bearer token']:
            self.assertEqual((await self.client.get('/api/projects', headers={'Authorization':value})).status_code, 401)

    async def test_cross_origin_rejected_but_same_https_origin_accepted(self):
        headers = self.auth() | {'Origin':'https://elsewhere.example'}
        self.assertEqual((await self.client.get('/api/projects', headers=headers)).status_code, 403)
        headers['Origin'] = 'https://studio.example'
        self.assertEqual((await self.client.get('/api/projects', headers=headers)).status_code, 200)


if __name__ == '__main__':
    unittest.main()
