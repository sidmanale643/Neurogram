"""Renderer-independent region metadata and calibrated anchors."""

REGION_COLORS = {"hippocampus":"#ffd38a","prefrontal":"#FF7A90","amygdala":"#ff7058","temporalCortex":"#A78BFA","parietalCortex":"#7ee8d3","basalGanglia":"#8B7CFF","cerebellum":"#7EE0B8","motorCortex":"#F6B26B","insula":"#e99fd1","associationCortex":"#5B7CFF","entorhinal":"#80d8d0"}
REGION_ANCHORS = {
 "hippocampus":{"label":"Hippocampus","role":"Binds events to their spatial and temporal context.","position":(0,-.85,.8),"hemispherePositions":{"left":(-.93,-.85,.8),"right":(.93,-.85,.8)},"color":REGION_COLORS["hippocampus"],"markerScale":.85},
 "prefrontal":{"label":"Prefrontal cortex","role":"Supports active recall, planning, and working control.","position":(0,.35,2.28),"activationRadius":(1.15,1.05,.78),"color":REGION_COLORS["prefrontal"],"markerScale":1.1},
 "associationCortex":{"label":"Association cortex","role":"Integrates concepts across knowledge and sensory systems.","position":(-1.25,.75,.85),"activationRadius":(.95,1.05,1.05),"color":REGION_COLORS["associationCortex"],"markerScale":1.15},
 "temporalCortex":{"label":"Temporal cortex","role":"Supports semantic knowledge and recognizable concepts.","position":(1.72,-.45,.35),"activationRadius":(.62,.9,1.12),"color":REGION_COLORS["temporalCortex"],"markerScale":1.1},
 "basalGanglia":{"label":"Basal ganglia","role":"Supports learned routines, habits, and procedural patterns.","position":(.62,-.12,.25),"activationRadius":(.95,.82,.95),"color":REGION_COLORS["basalGanglia"],"markerScale":.8},
 "cerebellum":{"label":"Cerebellum","role":"Coordinates timing and precision in practiced movement.","position":(.45,-1.3,-1.15),"activationRadius":(1.28,.72,1),"color":REGION_COLORS["cerebellum"],"markerScale":1.1},
 "motorCortex":{"label":"Motor cortex","role":"Represents and plans physical actions.","position":(1.15,1.35,.05),"activationRadius":(.72,.82,1.05),"color":REGION_COLORS["motorCortex"],"markerScale":1},
 "amygdala":{"label":"Amygdala","role":"Tags experiences with emotional salience.","position":(.82,-.78,1.02),"activationRadius":(.82,.72,.82),"color":REGION_COLORS["amygdala"],"markerScale":.72},
 "insula":{"label":"Insula","role":"Represents internal feelings and bodily state.","position":(1.48,.02,.48),"activationRadius":(.7,.82,.82),"color":REGION_COLORS["insula"],"markerScale":.9},
 "entorhinal":{"label":"Entorhinal cortex","role":"Supports spatial context and navigation through memory.","position":(1.08,-.92,.18),"activationRadius":(.82,.68,.88),"color":REGION_COLORS["entorhinal"],"markerScale":.76},
 "parietalCortex":{"label":"Parietal cortex","role":"Supports spatial attention and active information.","position":(.82,1.3,-1.08),"activationRadius":(1.05,.82,.95),"color":REGION_COLORS["parietalCortex"],"markerScale":1.1},
}
def get_region_anchor(region: str): return REGION_ANCHORS.get(region)
