"""Check every installed requirement; tolerate only OWW's unused TFLite extra.
openWakeWord 0.6.0 incorrectly mandates tflite-runtime on Linux even when its
explicit ONNX path is used. No CPython 3.12 tflite-runtime wheel is required.
"""
from importlib.metadata import distributions,version,PackageNotFoundError
from packaging.requirements import Requirement


def main():
    errors=[];ignored=[]
    for dist in distributions():
        for text in dist.requires or []:
            r=Requirement(text)
            if r.marker and not r.marker.evaluate({'extra':''}):continue
            if dist.metadata['Name'].lower()=='openwakeword' and r.name=='tflite-runtime':
                ignored.append(f'{dist.metadata["Name"]}: {r}')
                continue
            try: installed=version(r.name)
            except PackageNotFoundError:errors.append(f'{dist.metadata["Name"]}: missing {r}');continue
            if installed not in r.specifier:errors.append(f'{dist.metadata["Name"]}: {r}, installed {installed}')
    for error in errors:print(error)
    for item in ignored:print('ONNX-only packaging exception:',item)
    if errors:raise SystemExit(1)
    print('All active requirements satisfied; only the explicit TFLite packaging exception applies.')
if __name__=='__main__':main()
