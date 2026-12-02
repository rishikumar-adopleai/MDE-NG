"""Medical NLP, medical code crosswalk, negation detection, and transparent evidence search."""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# Comprehensive crosswalk of VA C&P, PACT Act / TERA, STR, and PWS-referenced medical codes
ICD10_CROSSWALK: dict[str, dict[str, str]] = {
    # Knee & Lower Leg
    "M25.561": {"display": "Pain in right knee", "bodyPart": "knee", "laterality": "right", "examCode": "knee"},
    "M25.562": {"display": "Pain in left knee", "bodyPart": "knee", "laterality": "left", "examCode": "knee"},
    "M25.569": {"display": "Pain in unspecified knee", "bodyPart": "knee", "laterality": "unspecified", "examCode": "knee"},
    "M17.0": {"display": "Bilateral primary osteoarthritis of knee", "bodyPart": "knee", "laterality": "bilateral", "examCode": "knee"},
    "M17.11": {"display": "Unilateral primary osteoarthritis, right knee", "bodyPart": "knee", "laterality": "right", "examCode": "knee"},
    "M17.12": {"display": "Unilateral primary osteoarthritis, left knee", "bodyPart": "knee", "laterality": "left", "examCode": "knee"},
    "M23.20": {"display": "Derangement of unspecified meniscus due to old tear or injury", "bodyPart": "knee", "laterality": "unspecified", "examCode": "knee"},
    "M23.21": {"display": "Derangement of anterior horn of medial meniscus, right knee", "bodyPart": "knee", "laterality": "right", "examCode": "knee"},
    "M23.22": {"display": "Derangement of anterior horn of medial meniscus, left knee", "bodyPart": "knee", "laterality": "left", "examCode": "knee"},
    "S83.511A": {"display": "Sprain of anterior cruciate ligament of right knee", "bodyPart": "knee", "laterality": "right", "examCode": "knee"},
    "S83.512A": {"display": "Sprain of anterior cruciate ligament of left knee", "bodyPart": "knee", "laterality": "left", "examCode": "knee"},
    # Shoulder & Upper Extremity
    "M25.511": {"display": "Pain in right shoulder", "bodyPart": "shoulder", "laterality": "right", "examCode": "shoulder"},
    "M25.512": {"display": "Pain in left shoulder", "bodyPart": "shoulder", "laterality": "left", "examCode": "shoulder"},
    "M75.101": {"display": "Rotator cuff tear or rupture, right shoulder", "bodyPart": "shoulder", "laterality": "right", "examCode": "shoulder"},
    "M75.102": {"display": "Rotator cuff tear or rupture, left shoulder", "bodyPart": "shoulder", "laterality": "left", "examCode": "shoulder"},
    "M75.41": {"display": "Impingement syndrome of right shoulder", "bodyPart": "shoulder", "laterality": "right", "examCode": "shoulder"},
    "M75.42": {"display": "Impingement syndrome of left shoulder", "bodyPart": "shoulder", "laterality": "left", "examCode": "shoulder"},
    "M77.11": {"display": "Lateral epicondylitis, right elbow", "bodyPart": "shoulder", "laterality": "right", "examCode": "elbow"},
    "M77.12": {"display": "Lateral epicondylitis, left elbow", "bodyPart": "shoulder", "laterality": "left", "examCode": "elbow"},
    # Hip, Ankle & Foot
    "M25.551": {"display": "Pain in right hip", "bodyPart": "hip", "laterality": "right", "examCode": "hip"},
    "M25.552": {"display": "Pain in left hip", "bodyPart": "hip", "laterality": "left", "examCode": "hip"},
    "M16.11": {"display": "Unilateral primary osteoarthritis, right hip", "bodyPart": "hip", "laterality": "right", "examCode": "hip"},
    "M16.12": {"display": "Unilateral primary osteoarthritis, left hip", "bodyPart": "hip", "laterality": "left", "examCode": "hip"},
    "M25.571": {"display": "Pain in right ankle and joints of right foot", "bodyPart": "ankle", "laterality": "right", "examCode": "ankle"},
    "M25.572": {"display": "Pain in left ankle and joints of left foot", "bodyPart": "ankle", "laterality": "left", "examCode": "ankle"},
    "M72.2": {"display": "Plantar fascial fibromatosis (plantar fasciitis)", "bodyPart": "foot", "laterality": "unspecified", "examCode": "foot"},
    "M21.40": {"display": "Flat foot [pes planus] (acquired), unspecified foot", "bodyPart": "foot", "laterality": "unspecified", "examCode": "foot"},
    # Spine (Back & Neck)
    "M54.5": {"display": "Low back pain", "bodyPart": "back", "laterality": "unspecified", "examCode": "back"},
    "M54.50": {"display": "Low back pain, unspecified", "bodyPart": "back", "laterality": "unspecified", "examCode": "back"},
    "M54.16": {"display": "Radiculopathy, lumbar region", "bodyPart": "back", "laterality": "unspecified", "examCode": "back"},
    "M51.26": {"display": "Other intervertebral disc displacement, lumbar region", "bodyPart": "back", "laterality": "unspecified", "examCode": "back"},
    "M51.27": {"display": "Other intervertebral disc displacement, lumbosacral region", "bodyPart": "back", "laterality": "unspecified", "examCode": "back"},
    "M47.816": {"display": "Spondylosis without myelopathy or radiculopathy, lumbar region", "bodyPart": "back", "laterality": "unspecified", "examCode": "back"},
    "M54.2": {"display": "Cervicalgia (neck pain)", "bodyPart": "neck", "laterality": "unspecified", "examCode": "neck"},
    "M54.12": {"display": "Radiculopathy, cervical region", "bodyPart": "neck", "laterality": "unspecified", "examCode": "neck"},
    "M50.20": {"display": "Other cervical disc displacement, unspecified cervical region", "bodyPart": "neck", "laterality": "unspecified", "examCode": "neck"},
    # Ear, Hearing & Tinnitus
    "H90.3": {"display": "Sensorineural hearing loss, bilateral", "bodyPart": "ear", "laterality": "bilateral", "examCode": "hearing"},
    "H90.5": {"display": "Unspecified sensorineural hearing loss", "bodyPart": "ear", "laterality": "unspecified", "examCode": "hearing"},
    "H91.90": {"display": "Unspecified hearing loss", "bodyPart": "ear", "laterality": "unspecified", "examCode": "hearing"},
    "H93.11": {"display": "Tinnitus, right ear", "bodyPart": "ear", "laterality": "right", "examCode": "hearing"},
    "H93.12": {"display": "Tinnitus, left ear", "bodyPart": "ear", "laterality": "left", "examCode": "hearing"},
    "H93.13": {"display": "Tinnitus, bilateral", "bodyPart": "ear", "laterality": "bilateral", "examCode": "hearing"},
    # Skin & Scars
    "L23.9": {"display": "Allergic contact dermatitis, unspecified cause", "bodyPart": "skin", "laterality": "unspecified", "examCode": "skin"},
    "L24.9": {"display": "Irritant contact dermatitis, unspecified cause", "bodyPart": "skin", "laterality": "unspecified", "examCode": "skin"},
    "L20.9": {"display": "Atopic dermatitis (eczema)", "bodyPart": "skin", "laterality": "unspecified", "examCode": "skin"},
    "L40.0": {"display": "Psoriasis vulgaris", "bodyPart": "skin", "laterality": "unspecified", "examCode": "skin"},
    "L90.5": {"display": "Scar conditions and fibrosis of skin", "bodyPart": "skin", "laterality": "unspecified", "examCode": "scars"},
    # Mental Health
    "F43.10": {"display": "Post-traumatic stress disorder (PTSD), unspecified", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
    "F43.12": {"display": "Post-traumatic stress disorder (PTSD), chronic", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
    "F32.9": {"display": "Major depressive disorder, single episode, unspecified", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
    "F33.1": {"display": "Major depressive disorder, recurrent, moderate", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
    "F41.1": {"display": "Generalized anxiety disorder", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
    "F43.20": {"display": "Adjustment disorder, unspecified", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
    # Headaches, TBI, ALS & Peripheral Nerves
    "G43.909": {"display": "Migraine, unspecified, not intractable", "bodyPart": "head", "laterality": "unspecified", "examCode": "migraine"},
    "G44.1": {"display": "Vascular headache / chronic headaches", "bodyPart": "head", "laterality": "unspecified", "examCode": "migraine"},
    "S06.0X0A": {"display": "Concussion without loss of consciousness, initial encounter", "bodyPart": "tbi", "laterality": "unspecified", "examCode": "tbi"},
    "S06.0X9A": {"display": "Concussion with loss of consciousness of unspecified duration", "bodyPart": "tbi", "laterality": "unspecified", "examCode": "tbi"},
    "F07.81": {"display": "Postconcussional syndrome", "bodyPart": "tbi", "laterality": "unspecified", "examCode": "tbi"},
    "G12.21": {"display": "Amyotrophic lateral sclerosis (ALS)", "bodyPart": "nerve", "laterality": "bilateral", "examCode": "nerve"},
    "G62.9": {"display": "Polyneuropathy / peripheral neuropathy", "bodyPart": "nerve", "laterality": "bilateral", "examCode": "nerve"},
    "G57.00": {"display": "Lesion of sciatic nerve", "bodyPart": "nerve", "laterality": "unspecified", "examCode": "nerve"},
    "G56.00": {"display": "Carpal tunnel syndrome, unspecified upper limb", "bodyPart": "nerve", "laterality": "unspecified", "examCode": "nerve"},
    "G56.01": {"display": "Carpal tunnel syndrome, right upper limb", "bodyPart": "nerve", "laterality": "right", "examCode": "nerve"},
    "G56.02": {"display": "Carpal tunnel syndrome, left upper limb", "bodyPart": "nerve", "laterality": "left", "examCode": "nerve"},
    # Endocrine
    "E11.9": {"display": "Type 2 diabetes mellitus without complications", "bodyPart": "endocrine", "laterality": "unspecified", "examCode": "diabetes"},
    "E11.42": {"display": "Type 2 diabetes mellitus with diabetic polyneuropathy", "bodyPart": "endocrine", "laterality": "unspecified", "examCode": "diabetes"},
    "E03.9": {"display": "Hypothyroidism, unspecified", "bodyPart": "endocrine", "laterality": "unspecified", "examCode": "endocrine"},
    # Respiratory, Sleep Apnea & PACT Act Sinus/Rhinitis
    "J45.909": {"display": "Unspecified asthma, uncomplicated", "bodyPart": "respiratory", "laterality": "unspecified", "examCode": "respiratory"},
    "J44.9": {"display": "Chronic obstructive pulmonary disease (COPD), unspecified", "bodyPart": "respiratory", "laterality": "unspecified", "examCode": "respiratory"},
    "J41.0": {"display": "Simple chronic bronchitis", "bodyPart": "respiratory", "laterality": "unspecified", "examCode": "respiratory"},
    "J84.10": {"display": "Pulmonary fibrosis / interstitial lung disease, unspecified", "bodyPart": "respiratory", "laterality": "bilateral", "examCode": "respiratory"},
    "G47.33": {"display": "Obstructive sleep apnea (adult) (pediatric)", "bodyPart": "respiratory", "laterality": "unspecified", "examCode": "sleep_apnea"},
    "J30.9": {"display": "Allergic rhinitis, unspecified", "bodyPart": "sinus", "laterality": "unspecified", "examCode": "sinus"},
    "J32.9": {"display": "Chronic sinusitis, unspecified", "bodyPart": "sinus", "laterality": "unspecified", "examCode": "sinus"},
    # Cardiovascular
    "I10": {"display": "Essential (primary) hypertension", "bodyPart": "cardiovascular", "laterality": "unspecified", "examCode": "cardiovascular"},
    "I25.10": {"display": "Atherosclerotic heart disease of native coronary artery (CAD)", "bodyPart": "cardiovascular", "laterality": "unspecified", "examCode": "cardiovascular"},
    "I48.91": {"display": "Unspecified atrial fibrillation", "bodyPart": "cardiovascular", "laterality": "unspecified", "examCode": "cardiovascular"},
    # Gastrointestinal
    "K21.9": {"display": "Gastro-esophageal reflux disease (GERD) without esophagitis", "bodyPart": "gi", "laterality": "unspecified", "examCode": "gi"},
    "K21.0": {"display": "Gastro-esophageal reflux disease (GERD) with esophagitis", "bodyPart": "gi", "laterality": "unspecified", "examCode": "gi"},
    "K58.9": {"display": "Irritable bowel syndrome (IBS) without diarrhea", "bodyPart": "gi", "laterality": "unspecified", "examCode": "gi"},
    "K29.70": {"display": "Gastritis, unspecified, without bleeding", "bodyPart": "gi", "laterality": "unspecified", "examCode": "gi"},
    # Genitourinary & Renal
    "N40.0": {"display": "Benign prostatic hyperplasia (BPH) without lower urinary tract symptoms", "bodyPart": "gu", "laterality": "unspecified", "examCode": "gu"},
    "N52.9": {"display": "Male erectile dysfunction, unspecified", "bodyPart": "gu", "laterality": "unspecified", "examCode": "gu"},
    "N18.9": {"display": "Chronic kidney disease (CKD), unspecified", "bodyPart": "gu", "laterality": "bilateral", "examCode": "gu"},
    # Eye & Special Senses
    "H26.9": {"display": "Unspecified cataract", "bodyPart": "eye", "laterality": "unspecified", "examCode": "eye"},
    "H40.9": {"display": "Unspecified glaucoma", "bodyPart": "eye", "laterality": "unspecified", "examCode": "eye"},
    "H35.30": {"display": "Unspecified macular degeneration", "bodyPart": "eye", "laterality": "unspecified", "examCode": "eye"},
    # 38 U.S.C. § 7332 Protected Confidentiality Conditions
    "B20": {"display": "Human immunodeficiency virus [HIV] disease (38 U.S.C. § 7332)", "bodyPart": "general", "laterality": "unspecified", "examCode": "general"},
    "D57.1": {"display": "Sickle-cell disease without crisis (38 U.S.C. § 7332)", "bodyPart": "general", "laterality": "unspecified", "examCode": "general"},
    "F10.20": {"display": "Alcohol dependence, uncomplicated (38 U.S.C. § 7332)", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
    "F19.20": {"display": "Other psychoactive substance dependence, uncomplicated (38 U.S.C. § 7332)", "bodyPart": "mental", "laterality": "unspecified", "examCode": "mental"},
}

CPT_CROSSWALK: dict[str, dict[str, str]] = {
    "92557": {"display": "Comprehensive audiometry threshold evaluation & speech recognition", "examCode": "hearing", "kind": "audiogram"},
    "92550": {"display": "Tympanometry and reflex threshold measurements", "examCode": "hearing", "kind": "audiogram"},
    "73560": {"display": "Radiologic examination (X-ray), knee; 1 or 2 views", "examCode": "knee", "kind": "imaging"},
    "73562": {"display": "Radiologic examination (X-ray), knee; 3 views", "examCode": "knee", "kind": "imaging"},
    "73721": {"display": "MRI any joint of lower extremity (without contrast)", "examCode": "knee", "kind": "imaging"},
    "73030": {"display": "Radiologic examination (X-ray), shoulder", "examCode": "shoulder", "kind": "imaging"},
    "73502": {"display": "Radiologic examination (X-ray), hip, unilateral, 2-3 views", "examCode": "hip", "kind": "imaging"},
    "73610": {"display": "Radiologic examination (X-ray), ankle, complete", "examCode": "ankle", "kind": "imaging"},
    "73630": {"display": "Radiologic examination (X-ray), foot, complete", "examCode": "foot", "kind": "imaging"},
    "72040": {"display": "Radiologic examination (X-ray), spine, cervical; 2 or 3 views", "examCode": "neck", "kind": "imaging"},
    "72141": {"display": "MRI spinal canal, cervical", "examCode": "neck", "kind": "imaging"},
    "72100": {"display": "Radiologic examination (X-ray), spine, lumbosacral", "examCode": "back", "kind": "imaging"},
    "72148": {"display": "MRI spinal canal, lumbar", "examCode": "back", "kind": "imaging"},
    "71045": {"display": "Radiologic examination (X-ray), chest; single view", "examCode": "respiratory", "kind": "imaging"},
    "71046": {"display": "Radiologic examination (X-ray), chest; 2 views", "examCode": "respiratory", "kind": "imaging"},
    "71250": {"display": "Computed tomography (CT), thorax, diagnostic; without contrast", "examCode": "respiratory", "kind": "imaging"},
    "95886": {"display": "Needle electromyography (EMG), complete extremity", "examCode": "nerve", "kind": "neuro"},
    "95910": {"display": "Nerve conduction studies (7-8 studies)", "examCode": "nerve", "kind": "neuro"},
    "94010": {"display": "Spirometry / Pulmonary Function Test (PFT)", "examCode": "respiratory", "kind": "pft"},
    "94060": {"display": "Bronchodilation responsiveness, spirometry pre- and post-bronchodilator", "examCode": "respiratory", "kind": "pft"},
    "94726": {"display": "Plethysmography for determination of lung volumes", "examCode": "respiratory", "kind": "pft"},
    "94729": {"display": "Diffusing capacity (DLCO)", "examCode": "respiratory", "kind": "pft"},
    "95810": {"display": "Polysomnography (sleep study); sleep staging with 4+ parameters", "examCode": "sleep_apnea", "kind": "sleep_study"},
    "93000": {"display": "Electrocardiogram (ECG/EKG), routine with interpretation", "examCode": "cardiovascular", "kind": "cardiac"},
    "93306": {"display": "Echocardiography, transthoracic, complete with Doppler", "examCode": "cardiovascular", "kind": "cardiac"},
    "43239": {"display": "Esophagogastroduodenoscopy (EGD) with biopsy", "examCode": "gi", "kind": "endoscopy"},
    "83036": {"display": "Hemoglobin; glycosylated (HbA1c)", "examCode": "diabetes", "kind": "lab"},
    "80053": {"display": "Comprehensive metabolic panel (CMP)", "examCode": "general", "kind": "lab"},
}

VASRD_CROSSWALK: dict[str, dict[str, str]] = {
    "5003": {"display": "Degenerative arthritis (osteoarthritis)", "bodyPart": "general", "examCode": "musculoskeletal"},
    "5260": {"display": "Leg, limitation of flexion of", "bodyPart": "knee", "examCode": "knee"},
    "5261": {"display": "Leg, limitation of extension of", "bodyPart": "knee", "examCode": "knee"},
    "5257": {"display": "Knee, other impairment of (recurrent subluxation/instability)", "bodyPart": "knee", "examCode": "knee"},
    "5201": {"display": "Arm, limitation of motion of", "bodyPart": "shoulder", "examCode": "shoulder"},
    "5251": {"display": "Thigh, limitation of extension of (hip)", "bodyPart": "hip", "examCode": "hip"},
    "5252": {"display": "Thigh, limitation of flexion of (hip)", "bodyPart": "hip", "examCode": "hip"},
    "5271": {"display": "Ankle, limited motion of", "bodyPart": "ankle", "examCode": "ankle"},
    "5276": {"display": "Flatfoot, acquired (pes planus)", "bodyPart": "foot", "examCode": "foot"},
    "5269": {"display": "Plantar fasciitis", "bodyPart": "foot", "examCode": "foot"},
    "5237": {"display": "Lumbosacral or cervical strain", "bodyPart": "back", "examCode": "back"},
    "5242": {"display": "Degenerative arthritis of the spine", "bodyPart": "back", "examCode": "back"},
    "5243": {"display": "Intervertebral disc syndrome (IVDS)", "bodyPart": "back", "examCode": "back"},
    "6006": {"display": "Retinopathy or maculopathy", "bodyPart": "eye", "examCode": "eye"},
    "6013": {"display": "Glaucoma, simple, primary, open angle", "bodyPart": "eye", "examCode": "eye"},
    "6027": {"display": "Cataract", "bodyPart": "eye", "examCode": "eye"},
    "6100": {"display": "Impairment of auditory acuity (hearing loss)", "bodyPart": "ear", "examCode": "hearing"},
    "6260": {"display": "Tinnitus, recurrent", "bodyPart": "ear", "examCode": "hearing"},
    "6510": {"display": "Sinusitis, pansinusitis, chronic", "bodyPart": "sinus", "examCode": "sinus"},
    "6522": {"display": "Allergic or vasomotor rhinitis", "bodyPart": "sinus", "examCode": "sinus"},
    "6602": {"display": "Asthma, bronchial", "bodyPart": "respiratory", "examCode": "respiratory"},
    "6604": {"display": "Chronic obstructive pulmonary disease (COPD)", "bodyPart": "respiratory", "examCode": "respiratory"},
    "6847": {"display": "Sleep apnea syndromes (obstructive, central, mixed)", "bodyPart": "respiratory", "examCode": "sleep_apnea"},
    "7005": {"display": "Arteriosclerotic heart disease (coronary artery disease)", "bodyPart": "cardiovascular", "examCode": "cardiovascular"},
    "7010": {"display": "Supraventricular tachycardia / atrial fibrillation", "bodyPart": "cardiovascular", "examCode": "cardiovascular"},
    "7101": {"display": "Hypertensive vascular disease (hypertension)", "bodyPart": "cardiovascular", "examCode": "cardiovascular"},
    "7206": {"display": "Gastroesophageal reflux disease (GERD)", "bodyPart": "gi", "examCode": "gi"},
    "7319": {"display": "Irritable colon syndrome (IBS)", "bodyPart": "gi", "examCode": "gi"},
    "7346": {"display": "Hernia hiatal / legacy GERD rating code", "bodyPart": "gi", "examCode": "gi"},
    "7522": {"display": "Penis, deformity, with loss of erectile power (ED)", "bodyPart": "gu", "examCode": "gu"},
    "7527": {"display": "Prostate gland injuries, infections, hypertrophy (BPH)", "bodyPart": "gu", "examCode": "gu"},
    "7800": {"display": "Burn scar(s) of the head, face, or neck; scar(s) of the head, face, or neck", "bodyPart": "skin", "examCode": "scars"},
    "7804": {"display": "Scar(s), unstable or painful", "bodyPart": "skin", "examCode": "scars"},
    "7806": {"display": "Dermatitis or eczema", "bodyPart": "skin", "examCode": "skin"},
    "7913": {"display": "Diabetes mellitus", "bodyPart": "endocrine", "examCode": "diabetes"},
    "8017": {"display": "Amyotrophic lateral sclerosis (ALS)", "bodyPart": "nerve", "examCode": "nerve"},
    "8045": {"display": "Residuals of traumatic brain injury (TBI)", "bodyPart": "tbi", "examCode": "tbi"},
    "8100": {"display": "Migraine", "bodyPart": "head", "examCode": "migraine"},
    "8515": {"display": "Paralysis of median nerve (carpal tunnel syndrome)", "bodyPart": "nerve", "examCode": "nerve"},
    "8520": {"display": "Sciatic nerve paralysis / neuropathy", "bodyPart": "nerve", "examCode": "nerve"},
    "9304": {"display": "Dementia / neurocognitive disorder due to head trauma", "bodyPart": "tbi", "examCode": "tbi"},
    "9400": {"display": "Generalized anxiety disorder", "bodyPart": "mental", "examCode": "mental"},
    "9411": {"display": "Posttraumatic stress disorder (PTSD)", "bodyPart": "mental", "examCode": "mental"},
    "9434": {"display": "Major depressive disorder", "bodyPart": "mental", "examCode": "mental"},
}

BODY_PART_SYNONYMS: dict[str, tuple[str, ...]] = {
    "knee": ("knee", "patella", "patellofemoral", "meniscus", "cruciate", "acl", "mcl", "pcl", "tibiofemoral", "genu", "flexion", "extension", "lower leg", "gait", "stairs", "instability"),
    "shoulder": ("shoulder", "rotator cuff", "acromioclavicular", "deltoid", "glenohumeral", "clavicle", "abduction", "arm", "overhead", "impingement", "elbow", "epicondylitis"),
    "hip": ("hip", "femoral", "acetabular", "trochanteric", "groin", "thigh", "pelvis", "pelvic"),
    "ankle": ("ankle", "malleolus", "achilles", "talus", "subtalar", "dorsiflexion", "plantarflexion"),
    "foot": ("foot", "feet", "plantar", "fasciitis", "pes planus", "flatfoot", "metatarsal", "heel", "arch", "orthotics"),
    "back": ("back", "lumbar", "lumbosacral", "thoracolumbar", "spine", "spinal", "disc", "herniated", "sciatica", "vertebra", "ivds", "spondylosis", "slr"),
    "neck": ("neck", "cervical", "cervicalgia", "c-spine"),
    "ear": ("hearing", "auditory", "audiology", "audiogram", "audiometric", "tinnitus", "ringing", "ear", "cochlear", "acoustic", "decibel", "db", "speech discrimination", "noise exposure", "machinery", "snhl", "pure tone"),
    "sinus": ("sinus", "sinusitis", "rhinitis", "nasal", "turbinate", "polyps", "congestion", "post-nasal", "burn pit", "particulate"),
    "skin": ("skin", "dermatitis", "eczema", "rash", "lesion", "pruritus", "itching", "erythema", "plaque", "psoriasis", "scar", "keloid", "topical", "hydrocortisone", "triamcinolone", "bsa"),
    "mental": ("ptsd", "depression", "depressive", "anxiety", "panic", "insomnia", "nightmare", "trauma", "stressor", "mental", "psychiatric", "mood", "counseling", "behavioral", "mst", "hypervigilance"),
    "head": ("headache", "migraine", "prostrating", "photophobia", "phonophobia", "aura", "head pain", "sumatriptan"),
    "tbi": ("tbi", "traumatic brain injury", "concussion", "blast", "loss of consciousness", "loc", "alteration of consciousness", "aoc", "post-traumatic amnesia", "postconcussive", "cognitive"),
    "nerve": ("nerve", "neuropathy", "radiculopathy", "paresthesia", "numbness", "tingling", "sciatic", "carpal tunnel", "median nerve", "emg", "weakness", "als", "amyotrophic lateral sclerosis"),
    "endocrine": ("diabetes", "a1c", "hba1c", "insulin", "metformin", "glucose", "hyperglycemia", "hypoglycemia", "endocrine", "thyroid", "hypothyroidism"),
    "respiratory": ("asthma", "bronchitis", "copd", "sleep apnea", "osa", "cpap", "bipap", "ahi", "polysomnography", "shortness of breath", "dyspnea", "wheezing", "inhaler", "albuterol", "spirometry", "fev1", "fvc", "dlco"),
    "cardiovascular": ("hypertension", "blood pressure", "bp", "cardiac", "heart", "arrhythmia", "atrial fibrillation", "afib", "chest pain", "coronary", "cad", "echocardiogram", "lvef", "ejection fraction"),
    "gi": ("gerd", "reflux", "heartburn", "esophagitis", "stricture", "dysphagia", "hiatal hernia", "ibs", "irritable bowel", "gastritis", "abdominal pain", "endoscopy", "egd", "omeprazole", "pantoprazole"),
    "gu": ("prostate", "bph", "urinary", "nocturia", "kidney", "renal", "ckd", "egfr", "erectile dysfunction", "impotence", "psa"),
    "eye": ("eye", "vision", "visual", "cataract", "glaucoma", "retina", "retinopathy", "macular", "optic", "intraocular"),
}

CONTENTION_TO_BODY_PARTS: dict[str, tuple[str, ...]] = {
    "knee": ("knee",),
    "shoulder": ("shoulder",),
    "elbow": ("shoulder",),
    "hip": ("hip",),
    "ankle": ("ankle",),
    "foot": ("foot", "ankle"),
    "flatfoot": ("foot",),
    "plantar": ("foot",),
    "back": ("back",),
    "lumbar": ("back",),
    "spine": ("back", "neck"),
    "neck": ("neck", "back"),
    "cervical": ("neck",),
    "hearing": ("ear",),
    "tinnitus": ("ear",),
    "sinus": ("sinus",),
    "sinusitis": ("sinus",),
    "rhinitis": ("sinus",),
    "skin": ("skin",),
    "dermatitis": ("skin",),
    "eczema": ("skin",),
    "rash": ("skin",),
    "scar": ("skin",),
    "mental": ("mental",),
    "ptsd": ("mental",),
    "depression": ("mental",),
    "anxiety": ("mental",),
    "migraine": ("head",),
    "headache": ("head",),
    "tbi": ("tbi", "head"),
    "concussion": ("tbi", "head"),
    "als": ("nerve",),
    "nerve": ("nerve",),
    "neuropathy": ("nerve",),
    "radiculopathy": ("nerve",),
    "carpal tunnel": ("nerve",),
    "diabetes": ("endocrine",),
    "thyroid": ("endocrine",),
    "asthma": ("respiratory",),
    "copd": ("respiratory",),
    "bronchitis": ("respiratory",),
    "sleep apnea": ("respiratory",),
    "hypertension": ("cardiovascular",),
    "heart": ("cardiovascular",),
    "coronary": ("cardiovascular",),
    "gerd": ("gi",),
    "reflux": ("gi",),
    "ibs": ("gi",),
    "bowel": ("gi",),
    "prostate": ("gu",),
    "kidney": ("gu",),
    "erectile": ("gu",),
    "eye": ("eye",),
    "vision": ("eye",),
    "cataract": ("eye",),
    "glaucoma": ("eye",),
}

NON_CLINICAL_CATEGORIES = {
    "va-request",
    "examination-requests",
    "claims-and-applications",
    "authorization-consent",
    "representation",
    "administrative-correspondence",
    "insurance-financial",
    "military-personnel",
}

BOILERPLATE_LINE_RE = re.compile(
    r"^(?:section\s+[ivx0-9]+|va\s+form|omb\s+control|privacy\s+act|synthetic\s+test\s+data|"
    r"mde-ng\s+ocr|note:\s+this\s+cover|does\s+the\s+veteran|did\s+the\s+veteran|is\s+there|indicate\s+|check\s+(?:all|one)|"
    r"if\s+checked|if\s+yes|explain\s+in|respondent\s+burden|page\s+\d+\s+of\s+\d+|"
    r"please\s+(?:identify|list|provide|specify|describe|explain|complete)|"
    r"(?:name\s+of\s+veteran|veteran'?s\s+name|date\s+of\s+exam|claim\s+number|social\s+security)|"
    r"symptoms,\s*diagnosis,\s*treatment|treating\s+organization|sign\s+each\s+entry|"
    r"fictional\s+service\s+treatment|e\.g\.\s*,?\s*service\s+treatment)",
    re.IGNORECASE,
)


def is_clinical_document(doc: dict) -> bool:
    if doc.get("classificationStatus") == "excluded" or doc.get("isExcluded") or doc.get("administrativeOnly"):
        return False
    if doc.get("category") in NON_CLINICAL_CATEGORIES:
        return False
    title_l = f"{doc.get('title', '')} {doc.get('sourceReference', '')}".casefold()
    if any(tok in title_l for tok in ("21-526", "21-4142", "21-22", "21-10210", "eob", "explanation of benefits", "esr_intake_cover")):
        return False
    return True


ABBREVIATION_EXPANSIONS: dict[str, tuple[str, ...]] = {
    "sob": ("shortness of breath", "dyspnea"),
    "doe": ("dyspnea on exertion", "shortness of breath"),
    "htn": ("hypertension", "high blood pressure"),
    "gerd": ("gastroesophageal reflux", "reflux", "heartburn", "esophagitis"),
    "egd": ("esophagogastroduodenoscopy", "upper endoscopy"),
    "ppi": ("proton pump inhibitor", "omeprazole", "pantoprazole"),
    "dm": ("diabetes mellitus", "diabetes", "a1c", "glucose"),
    "dm2": ("type 2 diabetes", "diabetes mellitus", "a1c", "glucose"),
    "osa": ("obstructive sleep apnea", "sleep apnea", "cpap"),
    "ahi": ("apnea hypopnea index", "sleep apnea"),
    "psg": ("polysomnography", "sleep study"),
    "rom": ("range of motion", "flexion", "extension", "goniometer"),
    "oa": ("osteoarthritis", "degenerative joint disease", "arthritis"),
    "djd": ("degenerative joint disease", "osteoarthritis", "arthritis"),
    "ddd": ("degenerative disc disease", "intervertebral disc", "spine"),
    "ivds": ("intervertebral disc syndrome", "disc herniation", "radiculopathy"),
    "slr": ("straight leg raise", "sciatica", "radiculopathy"),
    "acl": ("anterior cruciate ligament", "knee instability"),
    "mcl": ("medial collateral ligament", "knee"),
    "orif": ("open reduction internal fixation", "fracture surgery"),
    "tka": ("total knee arthroplasty", "knee replacement"),
    "ckd": ("chronic kidney disease", "renal", "egfr", "creatinine"),
    "cad": ("coronary artery disease", "ischemic heart", "angina"),
    "mi": ("myocardial infarction", "heart attack", "coronary"),
    "chf": ("congestive heart failure", "heart failure", "ejection fraction"),
    "afib": ("atrial fibrillation", "arrhythmia"),
    "lvef": ("left ventricular ejection fraction", "ejection fraction"),
    "bph": ("benign prostatic hyperplasia", "prostate", "urinary"),
    "ed": ("erectile dysfunction", "impotence"),
    "uti": ("urinary tract infection", "urinary"),
    "psa": ("prostate specific antigen", "prostate"),
    "ra": ("rheumatoid arthritis", "inflammatory arthritis"),
    "sle": ("lupus", "systemic lupus erythematosus"),
    "ibs": ("irritable bowel syndrome", "abdominal pain", "bowel"),
    "ptsd": ("post-traumatic stress disorder", "trauma", "nightmare"),
    "mst": ("military sexual trauma", "sexual assault", "harassment"),
    "mdd": ("major depressive disorder", "depression"),
    "gad": ("generalized anxiety disorder", "anxiety"),
    "tbi": ("traumatic brain injury", "concussion", "head injury"),
    "als": ("amyotrophic lateral sclerosis", "lou gehrig"),
    "loc": ("loss of consciousness", "concussion", "tbi"),
    "aoc": ("alteration of consciousness", "concussion", "tbi"),
    "pta": ("post-traumatic amnesia", "pure tone average"),
    "snhl": ("sensorineural hearing loss", "hearing loss", "audiogram"),
    "sts": ("significant threshold shift", "hearing loss"),
    "pft": ("pulmonary function test", "spirometry", "fev1"),
    "dlco": ("diffusing capacity", "pulmonary function"),
    "fvc": ("forced vital capacity", "spirometry"),
    "emg": ("electromyography", "nerve conduction"),
    "lbp": ("low back pain", "lumbar"),
    "copd": ("chronic obstructive pulmonary disease", "emphysema", "bronchitis"),
    "tera": ("toxic exposure risk activity", "burn pit", "airborne hazards"),
    "sha": ("separation health assessment", "pre-discharge"),
    "shpe": ("separation health and physical examination", "separation health assessment"),
    "ace": ("acceptable clinical evidence", "records review"),
    "imo": ("independent medical opinion", "medical opinion"),
    "fpow": ("former prisoner of war", "prisoner of war"),
    "hx": ("history",),
    "sx": ("symptoms",),
    "tx": ("treatment",),
    "dx": ("diagnosis",),
    "fx": ("fracture",),
}

CONTENTION_STOPWORDS = {
    "condition", "conditions", "disability", "status", "post", "and", "the", "due",
    "secondary", "with", "without", "for", "bilateral", "left", "right", "unspecified",
    "claimed", "chronic", "acute", "evaluation", "exam", "examination", "dbq", "of", "to",
}

CONTRAST_SPLIT_RE = re.compile(
    r"(?:,\s*(?:but|however|although|though|yet|whereas)\b|;\s*|\b(?:however|nevertheless|nonetheless)\b)",
    re.IGNORECASE,
)

PRE_NEGATION_RE = re.compile(
    r"\b(denies|denied|no\s+(?:evidence|history|signs?|report|complaints?|indication)\s+of|"
    r"negative\s+for|without\s+(?:evidence\s+of)?|rules?\s+out|ruled\s+out|no\s+acute|"
    r"no\s+current|unremarkable\s+for|free\s+of|not\s+present)\b",
    re.IGNORECASE,
)
POST_NEGATION_RE = re.compile(r"\b(denied|absent|ruled\s+out|negative|not\s+found)\b", re.IGNORECASE)
RESOLVED_RE = re.compile(r"\b(resolved|remission|healed|subsided|no\s+longer\s+present)\b", re.IGNORECASE)
SUSPECTED_RE = re.compile(r"\b(suspected|possible|probable|rule\s+out|likely|presumed|differential|questionable)\b", re.IGNORECASE)
FAMILY_HISTORY_RE = re.compile(r"\b(family\s+history|mother|father|sibling|brother|sister|parent)\b", re.IGNORECASE)
HISTORICAL_RE = re.compile(r"\b(history\s+of|prior|previous|historical|past\s+medical|in\s+20\d{2}|in\s+19\d{2}|years?\s+ago)\b", re.IGNORECASE)
TREATMENT_RE = re.compile(
    r"\b(sumatriptan|albuterol|insulin|metformin|cpap|bipap|physical\s+therapy|pt\b|surgery|arthroscopy|"
    r"brace|nsaid|ibuprofen|naproxen|meloxicam|steroid|prednisone|hydrocortisone|triamcinolone|"
    r"omeprazole|pantoprazole|famotidine|lisinopril|amlodipine|losartan|sertraline|venlafaxine|prazosin|"
    r"gabapentin|pregabalin|tamsulosin|sildenafil|riluzole|counseling|psychotherapy|inhaler|fluticasone)\b",
    re.IGNORECASE,
)
FUNCTIONAL_RE = re.compile(
    r"\b(unable\s+to|difficulty\s+(?:walking|standing|lifting|bending|sleeping|working|climbing|swallowing)|"
    r"missed\s+work|prostrating|incapacitating|limited\s+motion|painful\s+motion|instability|weakness|flare[-\s]?up)\b",
    re.IGNORECASE,
)
CLINICAL_STATEMENT_RE = re.compile(
    r"\b(dx|diagnosis|diagnosed|assessment|impression|chronic|pain|disorder|disease|syndrome|"
    r"injury|fracture|tear|strain|sprain|lesion|ulcer|reflux|infection|hypertrophy|carcinoma|"
    r"therapy|treatment|medication|prescribed|symptom|complaints?|abnormal|elevated)\b",
    re.IGNORECASE,
)
DISTRESS_RE = re.compile(
    r"\b(suicidal\s+ideation|thoughts?\s+of\s+self[-\s]?harm|kill\s+myself|want\s+to\s+die|"
    r"active\s+suicide|self[-\s]?harm\s+plan|imminent\s+danger\s+to\s+self|"
    r"domestic\s+violence|intimate\s+partner\s+violence|\bipv\b|"
    r"physical\s+abuse\s+by\s+(?:partner|spouse)|unsafe\s+at\s+home|afraid\s+to\s+go\s+home)\b",
    re.IGNORECASE,
)
IPV_RE = re.compile(
    r"\b(domestic\s+violence|intimate\s+partner\s+violence|\bipv\b|"
    r"physical\s+abuse\s+by\s+(?:partner|spouse)|unsafe\s+at\s+home|afraid\s+to\s+go\s+home)\b",
    re.IGNORECASE,
)
CRITICAL_FINDING_RE = re.compile(
    r"\b(critical\s+(?:value|result|finding|lab)|panic\s+value|life[-\s]?threatening|"
    r"immediate\s+(?:hospitalization|emergency\s+care)|hypertensive\s+crisis)\b",
    re.IGNORECASE,
)
PROTECTED_7332_RE = re.compile(
    r"\b(38\s*u\.?s\.?c\.?\s*§?\s*7332|substance\s+(?:use|abuse)\s+disorder|alcohol\s+(?:dependence|abuse)|"
    r"drug\s+addiction|sickle\s+cell|hiv\s+(?:positive|infection|disease))\b",
    re.IGNORECASE,
)

DATE_ISO_RE = re.compile(r"\b(20\d{2}|19\d{2})-(0[1-9]|1[0-2])-(0[1-9]|[12]\d|3[01])\b")
DATE_US_RE = re.compile(r"\b(0?[1-9]|1[0-2])/(0?[1-9]|[12]\d|3[01])/(19\d{2}|20\d{2})\b")
DATE_TEXT_RE = re.compile(
    r"\b(Jan(?:uary)?|Feb(?:ruary)?|Mar(?:ch)?|Apr(?:il)?|May|Jun(?:e)?|Jul(?:y)?|"
    r"Aug(?:ust)?|Sep(?:t(?:ember)?)?|Oct(?:ober)?|Nov(?:ember)?|Dec(?:ember)?)"
    r"\.?\s+(\d{1,2}),?\s+(19\d{2}|20\d{2})\b",
    re.IGNORECASE,
)
MONTH_MAP = {
    "jan": 1, "feb": 2, "mar": 3, "apr": 4, "may": 5, "jun": 6,
    "jul": 7, "aug": 8, "sep": 9, "oct": 10, "nov": 11, "dec": 12,
}

FLEXION_RE = re.compile(r"\bflexion(?:\s+(?:to|at|of|limited\s+to|measured\s+at|is|:|=))?\s*(\d{1,3})\s*(?:°|deg(?:rees?)?)?", re.IGNORECASE)
EXTENSION_RE = re.compile(r"\bextension(?:\s+(?:to|at|of|limited\s+to|measured\s+at|is|:|=))?\s*(-?\d{1,3})\s*(?:°|deg(?:rees?)?)?", re.IGNORECASE)
PAINFUL_MOTION_RE = re.compile(r"\bpain(?:ful\s+motion)?(?:\s+(?:begins?|onset|at))?\s*(\d{1,3})\s*(?:°|deg(?:rees?)?)", re.IGNORECASE)
ABDUCTION_RE = re.compile(r"\babduction(?:\s+(?:to|at|of|is|:|=))?\s*(\d{1,3})\s*(?:°|deg(?:rees?)?)?", re.IGNORECASE)
BSA_RE = re.compile(r"\b(\d{1,3})\s*%\s*(?:BSA|body\s+surface\s+area|skin\s+surface)\b", re.IGNORECASE)
AUDIOLOGY_DB_RE = re.compile(r"\b(\d{2,3})\s*dB(?:\s*(?:HL|at\s+\d+\s*Hz))?\b", re.IGNORECASE)
SPEECH_DISCRIM_RE = re.compile(r"\bspeech\s+(?:discrimination|recognition)[^.\d]{0,20}(\d{1,3})\s*%", re.IGNORECASE)
PTA_DB_RE = re.compile(r"\b(?:pure\s+tone\s+average|pta)[:\s=]*(\d{1,3}(?:\.\d+)?)\s*dB\b", re.IGNORECASE)
HBA1C_RE = re.compile(r"\b(?:hb)?a1c[:\s=]*(\d{1,2}(?:\.\d{1,2})?)\s*%?", re.IGNORECASE)
BP_RE = re.compile(r"\b(?:bp|blood\s+pressure)[:\s=]*(\d{2,3})/(\d{2,3})\b", re.IGNORECASE)
EGFR_RE = re.compile(r"\begfr[:\s=]*(\d{1,3}(?:\.\d+)?)\b", re.IGNORECASE)
FEV1_RE = re.compile(r"\bfev1[:\s=]*(\d{1,3}(?:\.\d+)?)\s*%?", re.IGNORECASE)
FVC_RE = re.compile(r"\bfvc[:\s=]*(\d{1,3}(?:\.\d+)?)\s*%?", re.IGNORECASE)
FEV1_FVC_RE = re.compile(r"\bfev1\s*/\s*fvc[:\s=]*(\d{1,3}(?:\.\d+)?)\s*%?", re.IGNORECASE)
AHI_RE = re.compile(r"\bahi[:\s=]*(\d{1,3}(?:\.\d+)?)(?:\s*(?:events?/hr|/hr|per\s+hour))?\b", re.IGNORECASE)
LVEF_RE = re.compile(r"\b(?:lvef|ejection\s+fraction)[:\s=]*(\d{1,2}(?:\.\d+)?)\s*%", re.IGNORECASE)
METS_RE = re.compile(r"\b(\d{1,2}(?:\.\d+)?)\s*mets?\b", re.IGNORECASE)

ICD10_RE = re.compile(r"\b([A-TV-Z]\d{2}(?:\.[0-9A-TV-Z]{1,4})?)\b")
ICD10_PREFIX_RE = re.compile(r"\b(?:icd(?:-?10(?:-?cm)?)?|dx|diagnosis)[:\s#]*$", re.IGNORECASE)
ICD9_RE = re.compile(r"\bicd-?9(?:-?cm)?[:\s#]*(\d{3}(?:\.\d{1,2})?)\b", re.IGNORECASE)
CPT_RE = re.compile(r"\bCPT[:\s#]*([0-9]{5})\b|\b(92557|92550|73560|73562|73721|73030|73502|73610|73630|72040|72141|72100|72148|71045|71046|71250|95886|95910|94010|94060|94726|94729|95810|93000|93306|43239|83036|80053)\b", re.IGNORECASE)
VASRD_RE = re.compile(r"\b(?:DC|Diagnostic\s+Code|VASRD)[:\s#]*(\d{4})\b", re.IGNORECASE)


def _load_optional_external_crosswalks() -> None:
    """Optionally merge offline JSON reference tables from backend/data/ with zero runtime network calls."""
    data_dir = Path(os.getenv("MDE_DATA_DIR") or (Path(__file__).resolve().parents[2] / "data"))
    for icd_name in ("icd10_cm.json", "icd10_crosswalk.json"):
        icd_path = data_dir / icd_name
        if icd_path.is_file():
            try:
                payload = json.loads(icd_path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    for code, meta in payload.items():
                        norm = str(code).strip().upper()
                        if norm and norm not in ICD10_CROSSWALK and isinstance(meta, dict) and meta.get("display"):
                            ICD10_CROSSWALK[norm] = {
                                "display": str(meta["display"]),
                                "bodyPart": str(meta.get("bodyPart") or "general"),
                                "laterality": str(meta.get("laterality") or "unspecified"),
                                "examCode": str(meta.get("examCode") or ""),
                            }
            except Exception as exc:
                logger.warning("Failed loading optional offline ICD-10 table %s (%s)", icd_name, type(exc).__name__)
    for vasrd_name in ("vasrd_codes.json", "vasrd_crosswalk.json"):
        vasrd_path = data_dir / vasrd_name
        if vasrd_path.is_file():
            try:
                payload = json.loads(vasrd_path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    for code, meta in payload.items():
                        norm = str(code).strip()
                        if norm and norm not in VASRD_CROSSWALK and isinstance(meta, dict) and meta.get("display"):
                            VASRD_CROSSWALK[norm] = {
                                "display": str(meta["display"]),
                                "bodyPart": str(meta.get("bodyPart") or "general"),
                                "examCode": str(meta.get("examCode") or ""),
                            }
            except Exception as exc:
                logger.warning("Failed loading optional offline VASRD table %s (%s)", vasrd_name, type(exc).__name__)


_load_optional_external_crosswalks()


def parse_clinical_date(text: str) -> str | None:
    if match := DATE_ISO_RE.search(text):
        return match.group(0)
    if match := DATE_US_RE.search(text):
        m, d, y = int(match.group(1)), int(match.group(2)), int(match.group(3))
        return f"{y:04d}-{m:02d}-{d:02d}"
    if match := DATE_TEXT_RE.search(text):
        mon = MONTH_MAP.get(match.group(1)[:3].lower())
        if mon:
            d, y = int(match.group(2)), int(match.group(3))
            return f"{y:04d}-{mon:02d}-{d:02d}"
    return None


def detect_laterality(text: str) -> str:
    lower = text.casefold()
    has_left = bool(re.search(r"\bleft\b|\blt\b|\b(?:os)\b", lower))
    has_right = bool(re.search(r"\bright\b|\brt\b|\b(?:od)\b", lower))
    has_bi = "bilateral" in lower or (has_left and has_right)
    if has_bi:
        return "bilateral"
    if has_left:
        return "left"
    if has_right:
        return "right"
    return "unspecified"


def extract_codes(text: str) -> list[dict[str, str]]:
    found: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for match in ICD10_RE.finditer(text):
        code = match.group(1).upper()
        # Require a decimal point, a known crosswalk match, or an explicit ICD/Dx label for 3-char tokens
        if "." not in code and code not in ICD10_CROSSWALK:
            prefix_window = text[max(0, match.start() - 20):match.start()]
            if not ICD10_PREFIX_RE.search(prefix_window):
                continue
        if ("ICD-10", code) not in seen:
            seen.add(("ICD-10", code))
            if code in ICD10_CROSSWALK:
                info = ICD10_CROSSWALK[code]
                found.append({
                    "system": "ICD-10-CM", "code": code, "display": info["display"],
                    "bodyPart": info["bodyPart"], "laterality": info["laterality"], "examCode": info["examCode"],
                })
            else:
                found.append({
                    "system": "ICD-10-CM", "code": code, "display": f"ICD-10-CM {code}",
                    "bodyPart": "general", "laterality": "unspecified", "examCode": "",
                })
    for match in ICD9_RE.finditer(text):
        code = match.group(1).strip()
        if ("ICD-9", code) not in seen:
            seen.add(("ICD-9", code))
            found.append({
                "system": "ICD-9-CM", "code": code, "display": f"ICD-9-CM {code} (legacy STR)",
                "bodyPart": "general", "laterality": "unspecified", "examCode": "",
            })
    for match in CPT_RE.finditer(text):
        code = (match.group(1) or match.group(2) or "").strip()
        if code in CPT_CROSSWALK and ("CPT", code) not in seen:
            seen.add(("CPT", code))
            info = CPT_CROSSWALK[code]
            found.append({
                "system": "CPT", "code": code, "display": info["display"],
                "examCode": info["examCode"], "kind": info["kind"],
            })
    for match in VASRD_RE.finditer(text):
        code = match.group(1).strip()
        if code in VASRD_CROSSWALK and ("VASRD", code) not in seen:
            seen.add(("VASRD", code))
            info = VASRD_CROSSWALK[code]
            found.append({
                "system": "VASRD", "code": code, "display": info["display"],
                "bodyPart": info["bodyPart"], "examCode": info["examCode"],
            })
    return found


def extract_measurements(text: str) -> dict[str, Any]:
    measurements: dict[str, Any] = {}
    if match := FLEXION_RE.search(text):
        measurements["flexion"] = int(match.group(1))
        measurements["unit"] = "degrees"
    if match := EXTENSION_RE.search(text):
        measurements["extension"] = int(match.group(1))
        measurements["unit"] = "degrees"
    if match := ABDUCTION_RE.search(text):
        measurements["abduction"] = int(match.group(1))
        measurements["unit"] = "degrees"
    if match := PAINFUL_MOTION_RE.search(text):
        measurements["painfulMotion"] = int(match.group(1))
        measurements["unit"] = "degrees"
    if match := BSA_RE.search(text):
        measurements["bsaPercent"] = int(match.group(1))
    if db_vals := [int(m.group(1)) for m in AUDIOLOGY_DB_RE.finditer(text)]:
        measurements["audiologyDb"] = db_vals[:8]
    if match := PTA_DB_RE.search(text):
        measurements["pureToneAverageDb"] = float(match.group(1))
    if match := SPEECH_DISCRIM_RE.search(text):
        measurements["speechDiscriminationPercent"] = int(match.group(1))
    if match := HBA1C_RE.search(text):
        val = float(match.group(1))
        measurements["hba1cPercent"] = val
        if val >= 10.0:
            measurements["criticalFlag"] = True
    if match := BP_RE.search(text):
        sys_bp, dia_bp = int(match.group(1)), int(match.group(2))
        measurements["bloodPressure"] = f"{sys_bp}/{dia_bp}"
        if sys_bp >= 180 or dia_bp >= 120:
            measurements["criticalFlag"] = True
    if match := EGFR_RE.search(text):
        val = float(match.group(1))
        measurements["egfr"] = val
        if val < 15.0:
            measurements["criticalFlag"] = True
    if match := FEV1_RE.search(text):
        measurements["fev1Percent"] = float(match.group(1))
    if match := FVC_RE.search(text):
        measurements["fvcPercent"] = float(match.group(1))
    if match := FEV1_FVC_RE.search(text):
        measurements["fev1FvcRatio"] = float(match.group(1))
    if match := AHI_RE.search(text):
        measurements["ahiEventsPerHour"] = float(match.group(1))
    if match := LVEF_RE.search(text):
        measurements["lvefPercent"] = float(match.group(1))
    if match := METS_RE.search(text):
        measurements["mets"] = float(match.group(1))
    if re.search(r"\bflare[-\s]?ups?\b", text, re.IGNORECASE):
        measurements["flareUpsDocumented"] = True
    if CRITICAL_FINDING_RE.search(text):
        measurements["criticalFlag"] = True
    return measurements


def document_pages_for_nlp(doc: dict) -> list[dict[str, Any]]:
    """Collect all readable page texts for a document without dropping any pages."""
    processing = doc.get("processing") or {}
    raw_pages = processing.get("allPages") or []
    seen_pages: dict[int, str] = {}
    for entry in raw_pages:
        p = int(entry.get("page") or 1)
        txt = (entry.get("text") or "").strip()
        if txt:
            seen_pages[p] = txt
    if not seen_pages:
        for entry in processing.get("sources") or []:
            p = int(entry.get("page") or 1)
            txt = (entry.get("text") or "").strip()
            if txt:
                seen_pages[p] = txt
    if not seen_pages:
        for entry in doc.get("syntheticExcerpts") or []:
            p = int(entry.get("pageNumber") or entry.get("page") or 1)
            txt = (entry.get("text") or "").strip()
            if txt:
                seen_pages[p] = txt
    if not seen_pages:
        for sec in doc.get("sections") or []:
            p = int(sec.get("startPage") or 1)
            txt = (sec.get("summary") or "").strip()
            if txt:
                seen_pages[p] = txt
    if not seen_pages and processing.get("summary"):
        seen_pages[1] = str(processing["summary"]).strip()
    return [{"page": p, "text": seen_pages[p]} for p in sorted(seen_pages)]


def split_clinical_sentences(page_text: str) -> list[str]:
    lines = [line.strip() for line in page_text.splitlines() if line.strip()]
    sentences: list[str] = []
    for line in lines:
        if BOILERPLATE_LINE_RE.match(line):
            continue
        if line.endswith("?") or ("[" in line and "]" in line and ("yes" in line.lower() or "no" in line.lower())):
            continue
        if line.isupper() and len(line) < 90:
            continue
        parts = re.split(r"(?<=[.!?;])\s+(?=[A-Z0-9])", line)
        for p in parts:
            cleaned = p.strip()
            if len(cleaned) < 12 or cleaned.endswith("?") or BOILERPLATE_LINE_RE.match(cleaned):
                continue
            if cleaned.isupper() and len(cleaned) < 90:
                continue
            alpha = [c for c in cleaned if c.isalpha()]
            if alpha and (sum(1 for c in alpha if c.isupper()) / len(alpha)) >= 0.72 and len(alpha) >= 15:
                continue
            if len(cleaned.split()) <= 3 and not re.search(r"\d", cleaned):
                continue
            sentences.append(cleaned)
    return sentences


def _extract_concept_tokens(text: str) -> list[str]:
    tokens = re.findall(r"[a-z0-9]{3,}", text.casefold())
    expanded: list[str] = []
    for tok in tokens:
        if tok in CONTENTION_STOPWORDS or tok.isdigit():
            continue
        expanded.append(tok)
        for syn in ABBREVIATION_EXPANSIONS.get(tok, ()):
            expanded.extend(w for w in re.findall(r"[a-z0-9]{3,}", syn) if w not in CONTENTION_STOPWORDS)
    return list(dict.fromkeys(expanded))


_NLP_LOCK = threading.Lock()
_NLP_RUNTIME: dict[str, Any] | None = None

_SECTION_ALIASES: dict[str, str] = {
    "history_of_present_illness": "HPI",
    "hpi": "HPI",
    "history of present illness": "HPI",
    "subjective": "HPI",
    "physical_exam": "Physical Exam",
    "physical_examination": "Physical Exam",
    "physical exam": "Physical Exam",
    "physical examination": "Physical Exam",
    "pe": "Physical Exam",
    "objective": "Physical Exam",
    "imaging": "Diagnostics",
    "labs_and_imaging": "Diagnostics",
    "labs": "Diagnostics",
    "laboratory": "Diagnostics",
    "diagnostics": "Diagnostics",
    "diagnostic_studies": "Diagnostics",
    "diagnostic studies": "Diagnostics",
    "radiology": "Diagnostics",
    "assessment": "Assessment",
    "assessment_and_plan": "Assessment",
    "assessment and plan": "Assessment",
    "impression": "Assessment",
    "diagnosis": "Assessment",
    "diagnoses": "Assessment",
    "past_medical_history": "Past Medical History",
    "past medical history": "Past Medical History",
    "pmh": "Past Medical History",
    "surgical_history": "Past Medical History",
    "family_history": "Family History",
    "family history": "Family History",
    "fhx": "Family History",
    "medications": "Medications",
    "current_medications": "Medications",
    "chief_complaint": "Chief Complaint",
    "chief complaint": "Chief Complaint",
}

_FALLBACK_SECTION_HEADER_RE = re.compile(
    r"^\s*(history\s+of\s+present\s+illness|hpi|physical\s+exam(?:ination)?|"
    r"diagnostics?|diagnostic\s+studies|imaging|labs?|laboratory|radiology|"
    r"assessment(?:\s+and\s+plan)?|impression|diagnos(?:is|es)|"
    r"past\s+medical\s+history|pmh|family\s+history|medications|chief\s+complaint)"
    r"\s*:?\s*(?:$|\S)",
    re.IGNORECASE,
)


def _normalize_section_name(raw_section: str | None) -> str:
    if not raw_section:
        return "Clinical Note"
    cleaned = str(raw_section).strip().rstrip(":").lower()
    if cleaned in _SECTION_ALIASES:
        return _SECTION_ALIASES[cleaned]
    underscored = cleaned.replace(" ", "_")
    if underscored in _SECTION_ALIASES:
        return _SECTION_ALIASES[underscored]
    return raw_section.strip().rstrip(":").replace("_", " ").title()


def _detect_section_spans_fallback(page_text: str) -> list[tuple[int, int, str]]:
    """Deterministic section header scanner used when medspaCy sectionizer is unavailable."""
    headers: list[tuple[int, str]] = []
    offset = 0
    for line in page_text.splitlines(keepends=True):
        stripped = line.strip()
        if stripped:
            m = _FALLBACK_SECTION_HEADER_RE.match(stripped)
            if m:
                headers.append((offset, _normalize_section_name(m.group(1))))
        offset += len(line)
    if not headers:
        return []
    spans: list[tuple[int, int, str]] = []
    for idx, (start, label) in enumerate(headers):
        end = headers[idx + 1][0] if idx + 1 < len(headers) else len(page_text)
        spans.append((start, end, label))
    return spans


def _build_clinical_nlp_runtime() -> dict[str, Any]:
    """Initialize medspaCy (Sectionizer + ConText + TargetMatcher) and optional scispaCy NER/linking."""
    try:
        import spacy
        import medspacy
        from medspacy.ner import TargetRule
        from medspacy.section_detection import SectionRule
    except Exception as exc:
        logger.info("medspaCy/spaCy unavailable (%s); using deterministic clinical NLP fallback.", type(exc).__name__)
        return {"nlp": None, "engine": "deterministic", "scispacy_model": None, "has_linker": False}

    scispacy_model: str | None = None
    has_linker = False
    nlp = None
    for candidate in ("en_core_sci_lg", "en_core_sci_md", "en_core_sci_sm"):
        try:
            if spacy.util.is_package(candidate):
                nlp = spacy.load(candidate)
                scispacy_model = candidate
                break
        except Exception:
            continue

    try:
        if nlp is not None:
            # Keep medspacy_pyrush before scispaCy's parser so clinical abbreviations do not split negation spans
            if "medspacy_pyrush" not in nlp.pipe_names:
                try:
                    if "parser" in nlp.pipe_names:
                        nlp.add_pipe("medspacy_pyrush", before="parser")
                    else:
                        nlp.add_pipe("medspacy_pyrush", first=True)
                except Exception:
                    pass
            for pipe_name in ("medspacy_target_matcher", "medspacy_context", "medspacy_sectionizer"):
                if pipe_name not in nlp.pipe_names:
                    nlp.add_pipe(pipe_name)
            try:
                import scispacy  # noqa: F401
                from scispacy.abbreviation import AbbreviationDetector  # noqa: F401
                if "abbreviation_detector" not in nlp.pipe_names:
                    nlp.add_pipe("abbreviation_detector")
            except Exception:
                pass
            if os.getenv("ENABLE_SCISPACY_UMLS_LINKER", "false").strip().lower() in {"1", "true", "yes"}:
                try:
                    from scispacy.linking import EntityLinker  # noqa: F401
                    if "scispacy_linker" not in nlp.pipe_names:
                        nlp.add_pipe("scispacy_linker", config={"resolve_abbreviations": True, "linker_name": "umls"})
                        has_linker = True
                except Exception:
                    pass
        else:
            nlp = medspacy.load(enable=["medspacy_pyrush", "medspacy_target_matcher", "medspacy_context"])
            if "medspacy_sectionizer" not in nlp.pipe_names:
                nlp.add_pipe("medspacy_sectionizer")

        if "medspacy_sectionizer" in nlp.pipe_names:
            sectionizer = nlp.get_pipe("medspacy_sectionizer")
            section_rules = [
                SectionRule(literal="History of Present Illness:", category="history_of_present_illness"),
                SectionRule(literal="HPI:", category="history_of_present_illness"),
                SectionRule(literal="Physical Exam:", category="physical_exam"),
                SectionRule(literal="Physical Examination:", category="physical_exam"),
                SectionRule(literal="Diagnostics:", category="diagnostics"),
                SectionRule(literal="Diagnostic Studies:", category="diagnostics"),
                SectionRule(literal="Imaging:", category="imaging"),
                SectionRule(literal="Labs:", category="labs_and_imaging"),
                SectionRule(literal="Assessment:", category="assessment"),
                SectionRule(literal="Assessment and Plan:", category="assessment_and_plan"),
                SectionRule(literal="Impression:", category="assessment"),
                SectionRule(literal="Past Medical History:", category="past_medical_history"),
                SectionRule(literal="Family History:", category="family_history"),
                SectionRule(literal="Medications:", category="medications"),
                SectionRule(literal="Chief Complaint:", category="chief_complaint"),
            ]
            sectionizer.add(section_rules)

        if "medspacy_target_matcher" in nlp.pipe_names:
            target_matcher = nlp.get_pipe("medspacy_target_matcher")
            target_rules: list[TargetRule] = []
            seen_literals: set[str] = set()
            for terms in BODY_PART_SYNONYMS.values():
                for term in terms:
                    t_lower = term.lower()
                    if t_lower not in seen_literals and len(t_lower) >= 3:
                        seen_literals.add(t_lower)
                        target_rules.append(TargetRule(literal=t_lower, category="CONDITION_OR_SYMPTOM"))
            for safety_phrase in (
                "suicidal ideation",
                "thoughts of self-harm",
                "self-harm",
                "kill myself",
                "want to die",
                "suicide",
                "domestic violence",
                "intimate partner violence",
                "ipv",
                "unsafe at home",
                "afraid to go home",
            ):
                if safety_phrase not in seen_literals:
                    seen_literals.add(safety_phrase)
                    target_rules.append(TargetRule(literal=safety_phrase, category="SAFETY_INDICATOR"))
            for med_term in (
                "sumatriptan", "albuterol", "insulin", "metformin", "cpap", "bipap", "physical therapy",
                "ibuprofen", "naproxen", "meloxicam", "prednisone", "hydrocortisone", "famotidine",
                "triamcinolone", "omeprazole", "pantoprazole", "lisinopril", "amlodipine", "losartan",
                "sertraline", "venlafaxine", "prazosin", "gabapentin", "pregabalin", "tamsulosin",
                "sildenafil", "riluzole",
            ):
                if med_term not in seen_literals:
                    seen_literals.add(med_term)
                    target_rules.append(TargetRule(literal=med_term, category="MEDICATION_OR_TREATMENT"))
            target_matcher.add(target_rules)
    except Exception as exc:
        logger.warning("Failed to configure medspaCy/scispaCy pipeline (%s); falling back to deterministic extractor.", type(exc).__name__)
        return {"nlp": None, "engine": "deterministic", "scispacy_model": None, "has_linker": False}

    engine = "scispacy+medspacy" if scispacy_model else "medspacy"
    return {
        "nlp": nlp,
        "engine": engine,
        "scispacy_model": scispacy_model,
        "has_linker": has_linker,
    }


def _get_clinical_nlp_runtime() -> dict[str, Any]:
    global _NLP_RUNTIME
    if _NLP_RUNTIME is not None:
        return _NLP_RUNTIME
    with _NLP_LOCK:
        if _NLP_RUNTIME is None:
            _NLP_RUNTIME = _build_clinical_nlp_runtime()
    return _NLP_RUNTIME


def _analyze_page_with_nlp(page_text: str) -> dict[str, Any]:
    """Run medspaCy Sectionizer + ConText (and optional scispaCy) on a page, with deterministic fallback."""
    runtime = _get_clinical_nlp_runtime()
    nlp = runtime.get("nlp")
    if nlp is None:
        return {
            "engine": "deterministic",
            "sections": _detect_section_spans_fallback(page_text),
            "entities": [],
            "abbreviations": [],
        }
    try:
        doc = nlp(page_text)
        section_spans: list[tuple[int, int, str]] = []
        for sec in getattr(doc._, "sections", []) or []:
            sec_span = getattr(sec, "section_span", None)
            if sec_span is not None:
                section_spans.append((sec_span.start_char, sec_span.end_char, _normalize_section_name(getattr(sec, "category", None))))
        if not section_spans:
            section_spans = _detect_section_spans_fallback(page_text)

        entities: list[dict[str, Any]] = []
        for ent in doc.ents:
            kb_ents = getattr(ent._, "kb_ents", None) or []
            entities.append({
                "start": ent.start_char,
                "end": ent.end_char,
                "text": ent.text,
                "label": ent.label_,
                "is_negated": bool(getattr(ent._, "is_negated", False)),
                "is_historical": bool(getattr(ent._, "is_historical", False)),
                "is_hypothetical": bool(getattr(ent._, "is_hypothetical", False)),
                "is_family": bool(getattr(ent._, "is_family", False)),
                "is_uncertain": bool(getattr(ent._, "is_uncertain", False)),
                "section": _normalize_section_name(getattr(ent._, "section_category", None)),
                "cuis": [str(cui) for cui, _score in kb_ents[:2]] if kb_ents else [],
            })

        abbreviations: list[dict[str, str]] = []
        for abrv in getattr(doc._, "abbreviations", []) or []:
            long_form = getattr(abrv._, "long_form", None)
            if long_form:
                abbreviations.append({"short": abrv.text, "long": str(long_form)})

        return {
            "engine": runtime["engine"],
            "sections": section_spans,
            "entities": entities,
            "abbreviations": abbreviations,
        }
    except Exception as exc:
        logger.warning("medspaCy/scispaCy page analysis failed (%s); falling back to deterministic extractor.", type(exc).__name__)
        return {
            "engine": "deterministic",
            "sections": _detect_section_spans_fallback(page_text),
            "entities": [],
            "abbreviations": [],
        }


def _section_for_span(start_char: int, end_char: int, section_spans: list[tuple[int, int, str]]) -> str:
    for sec_start, sec_end, label in section_spans:
        if sec_start <= start_char < sec_end or (sec_start <= end_char <= sec_end):
            return label
    return "Clinical Note"


def _evaluate_clause_negation(sentence: str, sent_ents: list[dict[str, Any]]) -> tuple[bool, bool]:
    """Evaluate clause-level negation so contrast clauses ('denies X, but reports Y') do not negate active findings."""
    clauses = [c.strip() for c in CONTRAST_SPLIT_RE.split(sentence) if c.strip()]
    if len(clauses) <= 1:
        regex_neg = bool(PRE_NEGATION_RE.search(sentence) or POST_NEGATION_RE.search(sentence))
        if sent_ents:
            non_safety = [e for e in sent_ents if e.get("label") != "SAFETY_INDICATOR"]
            target_pool = non_safety or sent_ents
            ent_neg = all(e["is_negated"] for e in target_pool)
            is_neg = ent_neg or (regex_neg and not any(not e["is_negated"] for e in non_safety))
        else:
            is_neg = regex_neg
        return is_neg, is_neg

    has_active_clinical_clause = False
    all_clinical_clauses_negated = True
    distress_negated = False

    for clause in clauses:
        clause_neg = bool(PRE_NEGATION_RE.search(clause) or POST_NEGATION_RE.search(clause))
        if DISTRESS_RE.search(clause) and clause_neg:
            distress_negated = True
        has_clinical_signal = bool(
            extract_codes(clause)
            or extract_measurements(clause)
            or TREATMENT_RE.search(clause)
            or FUNCTIONAL_RE.search(clause)
            or CLINICAL_STATEMENT_RE.search(clause)
            or any(
                re.search(rf"\b{re.escape(term)}\b", clause.casefold())
                for terms in BODY_PART_SYNONYMS.values()
                for term in terms
            )
        )
        if has_clinical_signal:
            if clause_neg:
                continue
            has_active_clinical_clause = True
            all_clinical_clauses_negated = False

    is_negated = False if has_active_clinical_clause else all_clinical_clauses_negated
    return is_negated, distress_negated


def extract_facts_for_document(esr_id: str, doc: dict) -> dict[str, Any]:
    """Run medspaCy/scispaCy + deterministic Medical NLP, code crosswalk, and safety extraction over every page."""
    pages = document_pages_for_nlp(doc)
    doc_id = doc["id"]
    doc_title = doc.get("title") or doc.get("sourceReference") or doc_id
    facts: list[dict[str, Any]] = []
    distress_alerts: list[dict[str, Any]] = []

    for page_obj in pages:
        page_num = page_obj["page"]
        page_text = page_obj["text"]
        page_date = parse_clinical_date(page_text[:450])
        page_nlp = _analyze_page_with_nlp(page_text)
        section_spans = page_nlp["sections"]
        page_entities = page_nlp["entities"]
        cursor = 0

        for sentence in split_clinical_sentences(page_text):
            idx = page_text.find(sentence, cursor)
            if idx != -1:
                s_start = idx
                cursor = idx + len(sentence)
            else:
                s_start = cursor
            s_end = s_start + len(sentence)

            sent_ents = [e for e in page_entities if e["start"] < s_end and e["end"] > s_start]
            section = _section_for_span(s_start, s_end, section_spans)
            if section == "Clinical Note" and sent_ents:
                for e in sent_ents:
                    if e["section"] != "Clinical Note":
                        section = e["section"]
                        break

            sent_lower = sentence.casefold()
            is_negated, distress_clause_negated = _evaluate_clause_negation(sentence, sent_ents)
            is_resolved = bool(RESOLVED_RE.search(sentence))
            is_hypothetical = bool(any(e["is_hypothetical"] for e in sent_ents))
            is_suspected = bool(SUSPECTED_RE.search(sentence) or any(e["is_uncertain"] for e in sent_ents))
            is_family = bool(
                FAMILY_HISTORY_RE.search(sentence)
                or section == "Family History"
                or any(e["is_family"] for e in sent_ents)
            )
            is_historical = bool(
                HISTORICAL_RE.search(sentence)
                or section == "Past Medical History"
                or any(e["is_historical"] for e in sent_ents)
            )
            sent_date = parse_clinical_date(sentence) or page_date

            # Sentence-level safety & distress detection (exclude negated, family-history, and hypothetical mentions)
            safety_ent_negated = any(e.get("label") == "SAFETY_INDICATOR" and e["is_negated"] for e in sent_ents)
            if (
                DISTRESS_RE.search(sentence)
                and not is_negated
                and not distress_clause_negated
                and not safety_ent_negated
                and not is_family
                and not is_hypothetical
            ):
                temporality = "historical" if (is_historical or is_resolved) else "current"
                is_ipv = bool(IPV_RE.search(sentence))
                distress_alerts.append({
                    "id": f"distress-{doc_id}-{page_num}-{hashlib.sha256(sentence.encode()).hexdigest()[:8]}",
                    "esrId": esr_id,
                    "documentId": doc_id,
                    "documentTitle": doc_title,
                    "pageNumber": page_num,
                    "section": section,
                    "category": "ipv-domestic-violence" if is_ipv else "suicide-self-harm",
                    "clinicalDate": sent_date or "",
                    "temporality": temporality,
                    "severity": "historical-review" if temporality == "historical" else "urgent",
                    "escalationStatus": "historical-note" if temporality == "historical" else "pending-escalation",
                    "excerpt": sentence[:320],
                    "reason": (
                        "Historical domestic/IPV mention detected; verify current claimant safety."
                        if (temporality == "historical" and is_ipv) else
                        "Potential active domestic/intimate partner violence (IPV) indicator detected. Immediate staff safety escalation required."
                        if is_ipv else
                        "Historical crisis/self-harm mention detected; verify current clinical safety status."
                        if temporality == "historical"
                        else "Potential active crisis/self-harm indicator detected in clinical documentation. Immediate staff escalation required."
                    ),
                })

            codes = extract_codes(sentence)
            for e in sent_ents:
                for cui in e.get("cuis") or []:
                    if not any(c.get("code") == cui for c in codes):
                        codes.append({"system": "UMLS", "code": cui, "display": e["text"]})

            measurements = extract_measurements(sentence)
            treatments = list(dict.fromkeys(m.group(0).lower() for m in TREATMENT_RE.finditer(sentence)))
            for e in sent_ents:
                if e.get("label") == "MEDICATION_OR_TREATMENT" and e["text"].lower() not in treatments:
                    treatments.append(e["text"].lower())

            functional = list(dict.fromkeys(m.group(0).lower() for m in FUNCTIONAL_RE.finditer(sentence)))
            matched_parts = [
                part for part, terms in BODY_PART_SYNONYMS.items()
                if any(re.search(rf"\b{re.escape(term)}\b", sent_lower) for term in terms)
            ]
            for code_info in codes:
                if bp := code_info.get("bodyPart"):
                    if bp not in matched_parts and bp != "general":
                        matched_parts.append(bp)

            if (
                not matched_parts
                and not codes
                and not measurements
                and not treatments
                and not functional
                and not sent_ents
                and not CLINICAL_STATEMENT_RE.search(sentence)
                and not DISTRESS_RE.search(sentence)
            ):
                continue

            laterality = detect_laterality(sentence)
            if laterality == "unspecified":
                for code_info in codes:
                    if code_info.get("laterality") and code_info["laterality"] != "unspecified":
                        laterality = code_info["laterality"]
                        break

            primary_part = matched_parts[0] if matched_parts else "general"
            assertion = (
                "negated" if is_negated else
                "resolved" if is_resolved else
                "family-history" if is_family else
                "hypothetical" if is_hypothetical else
                "suspected" if is_suspected else
                "historical" if is_historical else
                "present"
            )
            concept_tokens = _extract_concept_tokens(sentence)
            # Enrich conceptTokens with scispaCy detected entities, code descriptions, and resolved abbreviations
            for e in sent_ents:
                for tok in re.findall(r"[a-z0-9]{3,}", str(e.get("text") or "").casefold()):
                    if tok not in CONTENTION_STOPWORDS and not tok.isdigit() and tok not in concept_tokens:
                        concept_tokens.append(tok)
            for code_info in codes:
                for tok in re.findall(r"[a-z0-9]{3,}", str(code_info.get("display") or "").casefold()):
                    if tok not in CONTENTION_STOPWORDS and not tok.isdigit() and tok not in concept_tokens:
                        concept_tokens.append(tok)
            for abrv in page_nlp.get("abbreviations") or []:
                if abrv["short"].lower() in sent_lower:
                    for tok in re.findall(r"[a-z0-9]{3,}", abrv["long"].lower()):
                        if tok not in CONTENTION_STOPWORDS and tok not in concept_tokens:
                            concept_tokens.append(tok)

            is_protected_7332 = bool(
                PROTECTED_7332_RE.search(sentence)
                or any(c.get("code") in {"B20", "D57.1", "F10.20", "F19.20"} for c in codes)
            )
            digest = hashlib.sha256(f"{doc_id}:{page_num}:{sentence}".encode()).hexdigest()[:12]
            facts.append({
                "id": f"fact-{doc_id}-{page_num}-{digest}",
                "esrId": esr_id,
                "documentId": doc_id,
                "documentTitle": doc_title,
                "documentCategory": doc.get("category", "other"),
                "pageNumber": page_num,
                "section": section,
                "clinicalDate": sent_date or "",
                "bodyPart": primary_part,
                "bodyParts": matched_parts,
                "laterality": laterality,
                "assertion": assertion,
                "isNegated": is_negated,
                "isResolved": is_resolved,
                "isHypothetical": is_hypothetical,
                "isSuspected": is_suspected,
                "isFamilyHistory": is_family,
                "isHistorical": is_historical,
                "isProtected7332": is_protected_7332,
                "measurements": measurements,
                "treatments": treatments,
                "functionalLimitations": functional,
                "conceptTokens": concept_tokens,
                "codes": codes,
                "nlpEngine": page_nlp["engine"],
                "rawExcerpt": sentence[:500],
            })

    # Include structured lab panels already extracted in Stage 1
    lab_panels = (doc.get("extractedData") or {}).get("labPanels") or []
    for idx, panel in enumerate(lab_panels, 1):
        abnormal = [r for r in panel.get("results", []) if r.get("flag") in {"abnormal", "critical"}]
        critical = [r for r in panel.get("results", []) if r.get("flag") == "critical"]
        panel_name = panel.get("panelName", "Lab Panel")
        meas: dict[str, Any] = {"abnormalLabs": abnormal, "panelName": panel_name}
        if critical:
            meas["criticalFlag"] = True
        facts.append({
            "id": f"fact-{doc_id}-lab-{idx}",
            "esrId": esr_id,
            "documentId": doc_id,
            "documentTitle": doc_title,
            "documentCategory": "laboratory",
            "pageNumber": 1,
            "section": "Diagnostics",
            "clinicalDate": panel.get("collectionDate") or "",
            "bodyPart": "laboratory",
            "bodyParts": ["laboratory"],
            "laterality": "unspecified",
            "assertion": "present",
            "isNegated": False,
            "isResolved": False,
            "isHypothetical": False,
            "isSuspected": False,
            "isFamilyHistory": False,
            "isHistorical": False,
            "isProtected7332": False,
            "measurements": meas,
            "treatments": [],
            "functionalLimitations": [],
            "conceptTokens": _extract_concept_tokens(panel_name),
            "codes": [],
            "nlpEngine": "deterministic",
            "rawExcerpt": f"{panel_name}: {len(panel.get('results', []))} tests ({len(abnormal)} abnormal/critical).",
        })

    return {"facts": facts, "distressAlerts": distress_alerts, "pages": pages}


def contention_search_terms(contention_title: str, requested_dbqs: list[str] | None = None) -> tuple[list[str], set[str]]:
    """Expand contention title + requested DBQs into transparent clinical synonyms, abbreviations, body parts, and codes."""
    combined = " ".join([contention_title, *(requested_dbqs or [])]).casefold()
    raw_tokens = re.findall(r"[a-z0-9]{2,}", combined)
    terms: list[str] = []
    for w in raw_tokens:
        if w in CONTENTION_STOPWORDS or w.isdigit():
            continue
        if len(w) >= 3 or w in ABBREVIATION_EXPANSIONS:
            terms.append(w)
        for exp in ABBREVIATION_EXPANSIONS.get(w, ()):
            terms.append(exp)
            terms.extend(t for t in re.findall(r"[a-z0-9]{3,}", exp) if t not in CONTENTION_STOPWORDS)

    body_parts: set[str] = set()
    for trigger, mapped_parts in CONTENTION_TO_BODY_PARTS.items():
        if re.search(rf"\b{re.escape(trigger)}\b", combined):
            for part in mapped_parts:
                body_parts.add(part)
                terms.extend(BODY_PART_SYNONYMS.get(part, ()))

    # Add matching medical codes into transparent query expansion
    for code, info in ICD10_CROSSWALK.items():
        if info["bodyPart"] in body_parts or (info["examCode"] and info["examCode"] in combined):
            terms.append(code.casefold())
    for code, info in CPT_CROSSWALK.items():
        if info["examCode"] in body_parts or (info["examCode"] and info["examCode"] in combined):
            terms.append(code.casefold())
    for code, info in VASRD_CROSSWALK.items():
        if info["bodyPart"] in body_parts or (info["examCode"] and info["examCode"] in combined):
            terms.append(code.casefold())

    return list(dict.fromkeys(terms)), body_parts


def _laterality_compatible(target_lat: str, fact_lat: str) -> bool:
    if target_lat in ("", "unspecified", "bilateral") or fact_lat in ("", "unspecified", "bilateral"):
        return True
    return target_lat == fact_lat


def search_relevant_evidence(
    esr_id: str,
    contention: dict,
    documents: list[dict],
    clinical_facts: list[dict],
) -> dict[str, Any]:
    """Transparent Full-Text + Synonym + Concept + Excerpt-Ranked retrieval across all clinical documents."""
    title = contention.get("title", "")
    diagnostic_code = str(contention.get("diagnosticCode") or "").strip().casefold()
    target_lat = detect_laterality(title)
    core_terms = _extract_concept_tokens(" ".join([title, *(contention.get("requestedDbqNames") or [])]))
    terms, body_parts = contention_search_terms(title, contention.get("requestedDbqNames") or [])
    if diagnostic_code and diagnostic_code not in terms:
        terms.append(diagnostic_code)
    matched_pages: list[dict[str, Any]] = []
    seen_page_keys: set[tuple[str, int]] = set()

    for doc in documents:
        if not is_clinical_document(doc):
            continue
        for page_obj in document_pages_for_nlp(doc):
            page_num = page_obj["page"]
            text = page_obj["text"]
            sentences = split_clinical_sentences(text) or [text]
            relevant_sents: list[str] = []
            page_hits: list[str] = []
            score = 0.0

            for sent in sentences:
                s_lower = sent.casefold()
                core_hits = [t for t in core_terms if re.search(rf"\b{re.escape(t)}\b", s_lower)]
                syn_hits = [t for t in terms if re.search(rf"\b{re.escape(t)}\b", s_lower)]
                if core_hits or syn_hits:
                    sent_lat = detect_laterality(sent)
                    lat_factor = 1.2 if (target_lat in {"left", "right"} and sent_lat == target_lat) else (
                        0.35 if (target_lat in {"left", "right"} and sent_lat in {"left", "right"} and sent_lat != target_lat) else 1.0
                    )
                    score += (len(core_hits) * 3.0 + len(syn_hits) * 1.0) * lat_factor
                    relevant_sents.append(sent)
                    for h in (*core_hits, *syn_hits):
                        if h not in page_hits:
                            page_hits.append(h)

            if page_hits:
                key = (doc["id"], page_num)
                if key not in seen_page_keys:
                    seen_page_keys.add(key)
                    focused_excerpt = " ".join(relevant_sents) if relevant_sents else text
                    matched_pages.append({
                        "documentId": doc["id"],
                        "documentTitle": doc.get("title") or doc.get("sourceReference"),
                        "category": doc.get("category", "other"),
                        "page": page_num,
                        "clinicalDate": parse_clinical_date(text[:450]) or "",
                        "matchedTerms": page_hits[:10],
                        "relevanceScore": round(score, 2),
                        "excerpt": focused_excerpt,
                        "fullPageText": text,
                    })

    # Include structured clinical facts relevant to this contention (never pull unrelated body-part facts from shared pages)
    matched_facts: list[dict[str, Any]] = []
    for fact in clinical_facts:
        if fact.get("esrId") != esr_id:
            continue
        fact_parts = set(fact.get("bodyParts") or [fact.get("bodyPart")])
        fact_tokens = set(fact.get("conceptTokens") or [])
        fact_codes = {c.get("code", "").casefold() for c in fact.get("codes", [])}
        excerpt_lower = (fact.get("rawExcerpt") or "").casefold()
        fact_lat = fact.get("laterality", "unspecified")

        concept_match = bool(
            (fact_parts & body_parts)
            or (fact_tokens & set(core_terms))
            or (fact_codes & set(terms))
            or (diagnostic_code and diagnostic_code in fact_codes)
            or any(re.search(rf"\b{re.escape(t)}\b", excerpt_lower) for t in core_terms)
        )
        # Preserve secondary nerve facts alongside musculoskeletal claims, and abnormal labs for clinical review
        is_secondary_nerve = bool(body_parts & {"knee", "back", "neck", "shoulder"}) and ("nerve" in fact_parts)
        is_lab = fact.get("bodyPart") == "laboratory"
        if (concept_match and _laterality_compatible(target_lat, fact_lat)) or is_secondary_nerve or is_lab:
            matched_facts.append(fact)

    # Sort by relevance score descending, then chronological clinicalDate
    matched_pages.sort(key=lambda item: (-item.get("relevanceScore", 0.0), item["clinicalDate"] == "", item["clinicalDate"], item["documentTitle"], item["page"]))
    matched_facts.sort(key=lambda item: (not item.get("clinicalDate"), item.get("clinicalDate", ""), item.get("pageNumber", 1)))

    # Fallback: if no keyword matched yet and non-admin documents exist, expose non-excluded clinical docs so clinicians never miss records
    used_fallback = False
    if not matched_pages:
        for doc in documents:
            if not is_clinical_document(doc):
                continue
            for page_obj in document_pages_for_nlp(doc):
                matched_pages.append({
                    "documentId": doc["id"],
                    "documentTitle": doc.get("title") or doc.get("sourceReference"),
                    "category": doc.get("category", "other"),
                    "page": page_obj["page"],
                    "clinicalDate": parse_clinical_date(page_obj["text"][:450]) or "",
                    "matchedTerms": ["full-record fallback"],
                    "relevanceScore": 0.1,
                    "excerpt": page_obj["text"],
                    "fullPageText": page_obj["text"],
                })
                used_fallback = True

    return {
        "searchTerms": terms,
        "bodyParts": sorted(body_parts),
        "targetLaterality": target_lat,
        "matchedPages": matched_pages,
        "matchedFacts": matched_facts,
        "usedFallback": used_fallback,
    }


def detect_clinical_contradictions(matched_facts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Context-aware contradiction check comparing normalized concept, laterality, and temporality."""
    active = [
        f for f in matched_facts
        if not f.get("isNegated") and not f.get("isFamilyHistory") and not f.get("isResolved") and not f.get("isHistorical")
    ]
    negated = [
        f for f in matched_facts
        if f.get("isNegated") and not f.get("isFamilyHistory") and not f.get("isResolved")
    ]
    generic_ignore = {"pain", "normal", "exam", "note", "patient", "chronic", "acute", "history", "findings"}
    conflicts: list[dict[str, Any]] = []
    seen_pairs: set[tuple[str, str]] = set()

    for pos in active:
        pos_tokens = {t for t in (pos.get("conceptTokens") or []) if t not in generic_ignore}
        pos_codes = {c.get("code") for c in pos.get("codes", []) if c.get("code")}
        pos_lat = pos.get("laterality", "unspecified")
        pos_date = pos.get("clinicalDate", "")

        for neg in negated:
            neg_tokens = {t for t in (neg.get("conceptTokens") or []) if t not in generic_ignore}
            neg_codes = {c.get("code") for c in neg.get("codes", []) if c.get("code")}
            neg_lat = neg.get("laterality", "unspecified")
            neg_date = neg.get("clinicalDate", "")

            if not _laterality_compatible(pos_lat, neg_lat):
                continue
            # Different dated encounters (> 0 days apart when both dates exist) reflect progression, not contradiction
            if pos_date and neg_date and pos_date != neg_date:
                continue

            shared_concepts = sorted((pos_tokens & neg_tokens) | (pos_codes & neg_codes))
            if not shared_concepts:
                continue

            pair_key = tuple(sorted((pos["id"], neg["id"])))
            if pair_key in seen_pairs:
                continue
            seen_pairs.add(pair_key)
            conflicts.append({
                "concepts": shared_concepts[:5],
                "laterality": pos_lat if pos_lat != "unspecified" else neg_lat,
                "positiveCitation": f"{pos.get('documentTitle')} · p. {pos.get('pageNumber')}",
                "positiveExcerpt": pos.get("rawExcerpt", ""),
                "negatedCitation": f"{neg.get('documentTitle')} · p. {neg.get('pageNumber')}",
                "negatedExcerpt": neg.get("rawExcerpt", ""),
            })
    return conflicts
