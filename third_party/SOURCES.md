# Third-party sources

Files in this folder are unmodified copies of files published by Dobot under the MIT license.
Each subfolder carries the upstream `LICENSE`. They are data and reference files only; none of
the Python in `python-sdk-v3/dobot_api.py` is imported or executed by this project. Tests parse
its text as an independent check of the feedback packet layout.

Git stores these files byte for byte (see `.gitattributes`), so the checksums below hold on
every platform.

## python-sdk-v3

- Upstream: https://github.com/Dobot-Arm/TCP-IP-Python-V3
- Commit: `7fb060c9ad88332ec6fe8e768d72551c65af24f8` (2025-02-27T08:22:35Z)
- License: MIT, Copyright (c) 2022 Dobot
- Used for: the feedback packet layout (`dobot_api.py`, `MyType`) and the alarm tables.

| File | Upstream path | SHA-256 |
|---|---|---|
| `dobot_api.py` | `dobot_api.py` | `50f29612844705deba90889762f044d5b0c62fb13356bd39c27edab3cbebba8b` |
| `alarm_controller.json` | `files/alarm_controller.json` | `0db8e397f583423f6eabbe1238fa10f291955454fcc52d6872e78f706732f7bd` |
| `alarm_servo.json` | `files/alarm_servo.json` | `6093264cbf4ad3f7d7821249202e5bd2fd034a7e52dc2f7779fb984bf4b46009` |
| `LICENSE` | `LICENSE` | `0a77e3d967a6466037c2df91f2fc16417d6e06c781a033904aa1a96545061143` |

## ros-6axis

- Upstream: https://github.com/Dobot-Arm/TCP-IP-ROS-6AXis
- Commit: `0924e785f1827b7125ba4ba2bc3325811ed21c18` (2026-07-02T08:15:08Z)
- License: MIT, Copyright (c) 2023 Dobot
- Used for: the CR3 kinematic model and link meshes (simulator kinematics, 3D view).

| File | Upstream path | SHA-256 |
|---|---|---|
| `cr3_robot.urdf` | `dobot_description/urdf/cr3_robot.urdf` | `5338ac52a085a4233c80db2e33834e593a35a267a56df7c7eaec65347734372d` |
| `meshes/cr3/base_link.STL` | `dobot_description/meshes/cr3/base_link.STL` | `afd375689b848727d35991f6721d969c5bc692891a813df4e0596cc77f23ad87` |
| `meshes/cr3/Link1.STL` | `dobot_description/meshes/cr3/Link1.STL` | `5fbbe57a3145c92bee20aca69e5835ed07d0ba85f69accd9698f23e7a1117ad2` |
| `meshes/cr3/Link2.STL` | `dobot_description/meshes/cr3/Link2.STL` | `fc9db95433f3849915eaa10228f61f065db9fa8287f46c8e1896ed482edbae4c` |
| `meshes/cr3/Link3.STL` | `dobot_description/meshes/cr3/Link3.STL` | `1f9498c42028b80607ca7c013c8adfdd3322df7a7bf15eab45e6a502d84ce7b1` |
| `meshes/cr3/Link4.STL` | `dobot_description/meshes/cr3/Link4.STL` | `63ac09b1ee2da5b4ea4a8bd9823f7c0f84d7de281519fb00b87d6e895b009d29` |
| `meshes/cr3/Link5.STL` | `dobot_description/meshes/cr3/Link5.STL` | `b7d9f8021ff3a49083d6757449f1fd75e5ae5c2f31eb3735a13f4d40a53a86a6` |
| `meshes/cr3/Link6.STL` | `dobot_description/meshes/cr3/Link6.STL` | `ffd483e3e95683d83f82d034a804ed53f4e507a96fde910175b094ed0422059d` |
| `LICENSE` | `LICENSE` | `c9d6a1346f605762868bd877f1403126c684e4a5f4091d8d43d21b31ade3136f` |

## Updating

Fetch the same paths at a new commit, replace the files, and update the commit ids and
checksums above in the same change. `tests/` verifies the checksums.
