"""Once per installation, verify real Russian ASR and MP4 export using synthetic speech."""
import json
from pathlib import Path
import time

def run_check():
    import server
    from fastapi import UploadFile
    marker = server.STORAGE / 'installation-check.json'
    if marker.exists():
        return
    print('First installation check: sample video, Russian speech recognition and MP4 export.', flush=True)
    fixture = Path(__file__).resolve().parent / 'samples' / 'test-input.mp4'
    with fixture.open('rb') as source:
        project = server.upload(UploadFile(file=source, filename='test-input.mp4'))
    pid = project['id']
    project['name'] = 'Пример — русские субтитры'
    server.write_project(project)

    def wait(job):
        jid = job['job_id']
        last = None
        while True:
            state = server.job(jid)
            message = state.get('message')
            if message != last:
                print(message, flush=True)
                last = message
            if state['state'] == 'error':
                raise RuntimeError(message)
            if state['state'] == 'done':
                return state
            time.sleep(1)

    recognition = wait(server.transcribe(pid, {'model':'base','language':'ru'}))
    project = server.read_project(pid)
    if len(project['source_words']) < 5:
        raise RuntimeError('Sample speech recognition returned fewer than five words')
    states = server.layout(pid, project)
    result = wait(server.export(pid, project))
    filename = result['url'].rsplit('/', 1)[-1]
    media = server.probe(server.directory(pid) / filename)
    if (media['width'], media['height']) != (540, 960) or abs(media['duration']-project['media']['duration']) > .15:
        raise RuntimeError('Unexpected sample export dimensions or duration')
    report = {'passed':True,'python':server.sys.version.split()[0], 'sample_project':pid,
              'asr_words':len(project['source_words']), 'preview_states':len(states['states']),
              'export':media, 'export_url':result['url']}
    marker.write_text(json.dumps(report,ensure_ascii=False,indent=2),'utf-8')
    print('INSTALLATION CHECK PASSED: upload, Russian ASR, preview, save, MP4 export.', flush=True)
