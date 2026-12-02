"""Observable keypoint gestures, not a trained activity/fall classifier."""

import math


_ACTION_PRIORITY = {
    "both_hands_up": 4,
    "left_hand_up": 3,
    "right_hand_up": 3,
    "hands_not_raised": 2,
    "unknown": 1,
}


def _analyze_person(points):
    def valid(i):
        return (
            len(points) == 17
            and len(points[i]) == 3
            and all(math.isfinite(float(v)) for v in points[i])
            and points[i][2] >= 0.5
        )

    raised = []
    visible = []
    for side, shoulder, wrist in [("left", 5, 9), ("right", 6, 10)]:
        available = valid(shoulder) and valid(wrist)
        visible.append(available)
        raised.append(available and points[wrist][1] < points[shoulder][1] - 0.04)
    if all(raised):
        return {"label": "双手举起", "code": "both_hands_up", "basis": "双腕高于对应肩部"}
    if raised[0]:
        return {
            "label": "左手举起",
            "code": "left_hand_up",
            "basis": "左腕高于左肩；左右按人体自身定义",
        }
    if raised[1]:
        return {
            "label": "右手举起",
            "code": "right_hand_up",
            "basis": "右腕高于右肩；左右按人体自身定义",
        }
    if all(visible):
        return {
            "label": "未检测到举手",
            "code": "hands_not_raised",
            "basis": "双肩和双腕可见，未满足举手条件",
        }
    return {
        "label": "手部证据不足",
        "code": "unknown",
        "basis": "请让双肩及双手进入画面；不把遮挡当作未举手",
    }


def analyze_actions(people):
    if not people:
        return {
            "label": "未检测到人",
            "code": "unknown",
            "basis": "动作判断要求至少检测到一人",
        }
    results = [_analyze_person(points) for points in people]
    return max(results, key=lambda item: _ACTION_PRIORITY.get(item["code"], 0))
