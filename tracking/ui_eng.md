# Drone following mode requirements communication record

## 1. Requirements background

Communicated with Jiehan about the requirements for the drone following function. Currently, the drone following mode is mainly planned to have two options, and it is hoped that the function of controlling the behavior of the drone on the mobile phone will be added in the future.

---

# 2. Drone following mode

## 1. Gimbal-fixed horizontal following mode

### Function description

- The gimbal is fixed at a horizontal angle.
- The drone follows the target person from behind.
- The drone maintains the relative distance to the target person through position control.
- The gimbal maintains a horizontal attitude and does not actively adjust the pitch angle.

### Features

- Suitable for people following, sports shooting and other scenes.
- The shooting picture is more stable.
- The gimbal control logic is simple.

---

## 2. Set-height + gimbal-pitch following mode

### Function description

- Preset drone target flight altitude.
- The drone flies at the target altitude.
- Adjust the shooting angle by controlling the pitch of the gimbal to keep the target person within the frame.
- The drone follows the target position.

### Features

- Gimbal participates in target tracking.
- The shooting angle can be adjusted through the tilt of the gimbal.
- Suitable for scenes where the target subject needs to be kept in the frame.

---

# 3. Mobile terminal control requirements

It is hoped that drone behavior control can be achieved through the mobile phone.

The mobile phone mainly provides the following control functions:

---

## 1. Height control

### Function description

Control the drone target height through the slider.

Process:

- User adjusts target height.
- The mobile phone sends the height control instruction.
- The drone adjusts and maintains the corresponding altitude.

---

## 2. Ground/air status switching

### Function description

Added a status switch button to control the current operating status of the drone.

Status includes:

### Ground status

- The drone can perform a ground-follow task, for example following behind the target person along the ground.
- Ground mode does not use flight-altitude control.
- The two aerial follow modes are unavailable in Ground mode.

### Air status

- The drone enters flight status.
- Perform tasks based on the currently selected follow mode.
- The user can select either Gimbal-fixed horizontal following mode or Set-altitude + gimbal-pitch following mode.

---

## 3. Follow mode switch

### Function description

Added follow mode switch button.

Support:

- Gimbal-fixed horizontal following mode
- Gimbal-pitch follow mode

Users can select the current drone following method through the mobile phone.

The two modes are available only in Air mode. Ground mode uses ground-follow behavior and does not use flight-altitude control or aerial gimbal-follow modes.

---

## 4. Current UI interaction decisions

- The altitude slider is not shown initially or in Ground mode. It appears on the left side of the control area after the user selects Air mode.
- In Gimbal-fixed horizontal following mode, the altitude slider is greyed out and cannot be changed because the mode does not require a target flight altitude.
- In Set-altitude + gimbal-pitch following mode, the altitude slider sets the target flight altitude. The drone holds that altitude while the gimbal adjusts pitch to keep the target in frame.
- Ground mode has no selectable aerial follow mode. When switched to Air mode, the user can choose Gimbal-fixed horizontal following mode or Set-altitude + gimbal-pitch following mode.
- Put a recording control in the live-camera area, independent of Ground/Air and follow state. The user starts and stops recording from the phone.
- While recording, the drone saves the video to its local eMMC. After recording stops and the file is finalized, the phone downloads a copy to Files/Downloads. The original remains on the drone so a failed download can be retried.

---

# 5. Summary of current needs

Currently need to implement:

1. Two drone following modes:
   - The gimbal is fixed at a horizontal angle, following the target person from behind.
   - Set the flight height of the drone and adjust the target shooting angle by controlling the pitch angle (Pitch) of the gimbal to achieve follow-up.

2. Mobile phone control function:
   - Height slider control.
   - Ground/air status switching; Ground mode supports ground following but does not use altitude control.
   - Aerial follow mode switch.
   - Live-camera recording control, with the file retained locally on the drone and a copy downloaded to the phone.

The current stage focuses on function definition and does not involve specific UI design and interaction solutions.

Currently there is a demo of the website ui in control_server.py
