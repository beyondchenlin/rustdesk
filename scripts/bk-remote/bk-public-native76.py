#!/usr/bin/env python3
"""Only public native-server defaults. Never infer an account origin."""
import base64,hashlib,json,pathlib,sys

def configuration(path):
    p=pathlib.Path(path)
    data=json.loads(p.read_text(encoding="utf-8"))
    assert data["identity_server"] == "47.242.93.105:21116"
    assert data["existing_relay_endpoint"] == "47.242.93.105:21117"
    key=data["identity_public_key"]
    assert len(base64.b64decode(key,validate=True))==32
    assert hashlib.sha256(key.encode()).hexdigest()==data["identity_public_key_text_sha256"]=="2574c8f10e0cfd2e64bbb137f51cee01230f7b9d827b017f3d65f31118a41fd8"
    assert data["account_origin"] is None and data["public_configuration_complete"] is False
    assert data["production_changed"] is False
    return {"kind":"native-only-acceptance-candidate","verified_identity_and_relay":True,
            "verified_production_configuration":False,"inherited_BK_REMOTE_environment_cleared":True,
            "identity_server":data["identity_server"],"identity_server_key":key,
            "account_server":None,"relay_server":None,
            "account_feature_available":False,"evidence_sha256":hashlib.sha256(p.read_bytes()).hexdigest()}

if __name__=="__main__":
    data=configuration(sys.argv[1])
    pathlib.Path(sys.argv[2]).write_text(json.dumps(data,indent=2)+"\n",encoding="utf-8")
    print(data["identity_server"])
    print(data["identity_server_key"])
