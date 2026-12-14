"""Create a private pilot certificate. Copy the cert, never the key, to terminals."""
import argparse
import ipaddress
from datetime import datetime, timedelta, timezone
from pathlib import Path

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID, ExtendedKeyUsageOID


def create(hosts, output):
    output.mkdir(parents=True,exist_ok=True)
    certificate_path, key_path=output/"server.crt",output/"server.key"
    if certificate_path.exists() or key_path.exists():
        raise ValueError("Output already contains certificate/key; use a new directory to avoid replacing a trusted identity")
    names=[]
    for host in hosts:
        try:names.append(x509.IPAddress(ipaddress.ip_address(host)))
        except ValueError:names.append(x509.DNSName(host))
    key=rsa.generate_private_key(public_exponent=65537,key_size=3072)
    name=x509.Name([x509.NameAttribute(NameOID.COMMON_NAME,hosts[0])])
    now=datetime.now(timezone.utc)
    certificate=(x509.CertificateBuilder().subject_name(name).issuer_name(name)
                 .public_key(key.public_key()).serial_number(x509.random_serial_number())
                 .not_valid_before(now-timedelta(minutes=5)).not_valid_after(now+timedelta(days=365))
                 .add_extension(x509.SubjectAlternativeName(names),critical=False)
                 .add_extension(x509.BasicConstraints(ca=False,path_length=None),critical=True)
                 .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),critical=False)
                 .sign(key,hashes.SHA256()))
    key_path.write_bytes(key.private_bytes(serialization.Encoding.PEM,serialization.PrivateFormat.PKCS8,serialization.NoEncryption()))
    certificate_path.write_bytes(certificate.public_bytes(serialization.Encoding.PEM))
    print(f"Certificate: {certificate_path}\nPrivate key (server only): {key_path}")
    return certificate_path,key_path


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--host",action="append",required=True)
    parser.add_argument("--output",type=Path,required=True)
    args=parser.parse_args()
    create(args.host,args.output)
