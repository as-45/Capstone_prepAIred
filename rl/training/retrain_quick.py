"""
Quick PPO retrain — produces ppo_final.zip + vecnormalize.pkl compatible
with the current numpy/SB3 installation.
Trains for 300k steps (~2-3 min on CPU).
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
REPO_ROOT = ROOT.parent.parent
sys.path.insert(0, str(ROOT))                 # rl/training (simulated_candidate)
sys.path.insert(0, str(ROOT.parent / "env"))  # rl/env (interview_env)
sys.path.insert(0, str(REPO_ROOT))            # repo root

import numpy as np
from stable_baselines3 import PPO
from stable_baselines3.common.vec_env import DummyVecEnv, VecNormalize

from interview_env import InterviewEnv

SAVE_DIR = ROOT.parent / "checkpoints" / "seed_123"
STEPS    = 100_000
SEED     = 123

def make_env():
    """Build one InterviewEnv instance for the training vec-env factory.

    Args:
        None.

    Returns:
        InterviewEnv: A fresh environment instance that logs its turns to
            `retrain_log.csv` under this run's checkpoint directory.
    """
    env = InterviewEnv(log_file=str(SAVE_DIR / "retrain_log.csv"))
    return env


print(f"[retrain] Training PPO for {STEPS:,} steps (seed={SEED}) ...")

train_env = VecNormalize(DummyVecEnv([make_env]), norm_obs=True, norm_reward=True, clip_obs=10.0)

model = PPO(
    "MlpPolicy",
    train_env,
    learning_rate=3e-4,
    n_steps=2048,
    batch_size=64,
    n_epochs=10,
    gamma=0.99,
    gae_lambda=0.95,
    clip_range=0.2,
    verbose=1,
    seed=SEED,
    tensorboard_log=None,
)

model.learn(total_timesteps=STEPS)

# Save
SAVE_DIR.mkdir(parents=True, exist_ok=True)
model.save(str(SAVE_DIR / "ppo_final"))
train_env.save(str(SAVE_DIR / "vecnormalize.pkl"))

print(f"[retrain] Saved to {SAVE_DIR}")
print(f"[retrain] numpy={np.__version__}  done.")
