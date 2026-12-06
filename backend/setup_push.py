"""Create VAPID keys once and print PowerShell configuration (no private key output)."""
import argparse
import base64
from pathlib import Path
from cryptography.hazmat.primitives.serialization import Encoding,PublicFormat
from py_vapid import Vapid
parser=argparse.ArgumentParser()
parser.add_argument('--subject',required=True,help='Contact, e.g. mailto:admin@example.org')
args=parser.parse_args()
if not args.subject.startswith(('mailto:','https://')) or any(c in args.subject for c in "'\r\n"):
    parser.error('Use a mailto: contact or HTTPS URL')
key=Path(__file__).resolve().parent.parent/'vapid-private.pem'
if key.exists():vapid=Vapid.from_file(str(key))
else:
    vapid=Vapid();vapid.generate_keys();vapid.save_key(str(key))
public=base64.urlsafe_b64encode(vapid.public_key.public_bytes(Encoding.X962,PublicFormat.UncompressedPoint)).decode().rstrip('=')
print("$env:VAPID_PRIVATE_KEY='"+str(key).replace("'","''")+"'")
print("$env:VAPID_PUBLIC_KEY='"+public+"'")
print("$env:VAPID_SUBJECT='"+args.subject+"'")
print('# Run these commands in PowerShell, then restart main.py. Keep vapid-private.pem private.')
