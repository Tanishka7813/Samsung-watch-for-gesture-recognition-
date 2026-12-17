# HMM gesture recognition tutorial (right-arm EMG + accelerometer)

A beginner tutorial: how Hidden Markov Models work, then EMG-HMM, accelerometer-HMM
and two-stream likelihood fusion on 20 American Sign Language signs.
Independent of the Galaxy Watch code in the parent folder.

## Folder structure
```
HMM_EMG_Project/
  HMM_EMG_Accelerometer_Tutorial.ipynb   the tutorial (saved with outputs)
  requirements.txt
  README.md
  dataset/                               not committed to git
    10_ASL_Signs.zip                     used by the notebook
    15health_signs_5singers.zip          not used
    all/User*/<sign>_<id>.csv            extracted from 10_ASL_Signs.zip
    health_signs/                        not used
```

## Dataset
Mendeley: https://data.mendeley.com/datasets/wgswcr8z24/1
Download `10_ASL_Signs.zip` in a browser and put it in `dataset/`.
The notebook checks its SHA-256 and extracts it if `dataset/all/` is missing.

## Install and run (Windows PowerShell, inside HMM_EMG_Project)
```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\jupyter lab HMM_EMG_Accelerometer_Tutorial.ipynb
```
Then choose **Run > Run All Cells**. Allow 5 to 10 minutes; most of it is Section 8.
Tested with Python 3.12.

## Results of the saved run (accuracy)
| Approach | Unseen user (leave one user out) | Same user (leave one take out) |
|---|---|---|
| EMG-HMM | 13.5% | 82.5% |
| ACC-HMM | 24.2% | 91.6% |
| Two-stream | 29.1% | 95.4% |

## Limitations
The recordings are sub-sampled (about 50 rows per sign) with no timestamps and no
verified sampling rate, so there is no band-pass filtering of the real data and window
sizes are in rows. EMG/accelerometer synchronization cannot be verified. Details are in
Sections 2 and 9 of the notebook.
