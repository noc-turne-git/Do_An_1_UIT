-- Dedicated motorcycle graph, built from the upstream driving handlers.
-- This is an OSM-based planning estimate, not a live-traffic/navigation service.
package.path = package.path .. ';/opt/?.lua'
local base = dofile('/opt/car.lua')

local function motorcycle_setup()
  local profile = base.setup()
  profile.access_tags_hierarchy = Sequence { 'motorcycle', 'motor_vehicle', 'vehicle', 'access' }
  profile.restrictions = Sequence { 'motorcycle', 'motor_vehicle', 'vehicle' }
  profile.access_tag_whitelist['motorcycle'] = true
  profile.vehicle_width = 0.8
  profile.vehicle_length = 2.2
  profile.vehicle_height = 1.8
  profile.vehicle_weight = 250
  profile.vehicle_max_speed = 60
  profile.properties.weight_name = 'duration'
  profile.default_speed = 15
  profile.turn_penalty = 5
  profile.speeds = Sequence { highway = {
    trunk = 50, trunk_link = 30,
    primary = 45, primary_link = 25,
    secondary = 40, secondary_link = 25,
    tertiary = 35, tertiary_link = 20,
    unclassified = 25, residential = 25, living_street = 10, service = 15,
  } }
  -- Motorways are intentionally excluded for this local motorcycle profile.
  profile.avoid.motorway = true
  profile.avoid.motorway_link = true
  return profile
end

local function motorcycle_way(profile, way, result, relations)
  if way:get_value_by_key('motorroad') == 'yes' then return end
  base.process_way(profile, way, result, relations)
end

return {
  setup = motorcycle_setup,
  process_node = base.process_node,
  process_way = motorcycle_way,
  process_turn = base.process_turn,
}
