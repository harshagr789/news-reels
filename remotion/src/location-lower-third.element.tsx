import React from 'react';
import {BODY} from './fonts';
import {
	Easing,
	Interactive,
	interpolate,
	useCurrentFrame,
	useVideoConfig,
	type InteractiveTransformProps,
} from 'remotion';

const LocationLowerThirdInner: React.FC<
	InteractiveTransformProps & {
		readonly location?: string;
		readonly detail?: string;
		readonly accent?: string;
	}
> = ({location = 'Berlin, Germany', detail = '', accent = '#2563eb', style}) => {
	const frame = useCurrentFrame();
	// the entry and exit animations need ~2.4 s; a shorter label is cut rather than crashing the render
	const durationInFrames = Math.max(useVideoConfig().durationInFrames, 72);
	return (
		<Interactive.Div
			name="Container"
			showInTimeline={false}
			style={{
				position: 'relative',
				width: 900,
				height: 138,
				boxSizing: 'border-box',
				fontFamily: BODY,
				...style,
			}}
		>
			<Interactive.Svg
				name="Location pin"
				viewBox="0 0 64 80"
				style={{
					position: 'absolute',
					left: 0,
					top: 14,
					width: 84,
					height: 105,
					overflow: 'visible',
					filter: 'drop-shadow(0 6px 8px rgba(24, 24, 27, 0.14))',
					opacity: interpolate(
						frame,
						[0, 9, durationInFrames - 12, durationInFrames - 1],
						[0, 1, 1, 0],
						{
							extrapolateLeft: 'clamp',
							extrapolateRight: 'clamp',
						},
					),
					translate: interpolate(
						frame,
						[0, 16, durationInFrames - 14, durationInFrames - 1],
						['0px -10px', '0px 0px', '0px 0px', '0px -8px'],
						{
							easing: Easing.out(Easing.cubic),
							extrapolateLeft: 'clamp',
							extrapolateRight: 'clamp',
						},
					),
					scale: interpolate(
						frame,
						[0, 16, durationInFrames - 14, durationInFrames - 1],
						[0.88, 1, 1, 0.92],
						{
							easing: Easing.out(Easing.cubic),
							extrapolateLeft: 'clamp',
							extrapolateRight: 'clamp',
						},
					),
					transformOrigin: '52px 126px',
				}}
			>
				<path
					d="M32 3C15.4 3 4 15.4 4 31C4 50.8 22.1 69.6 29.3 76.2C30.8 77.6 33.2 77.6 34.7 76.2C41.9 69.6 60 50.8 60 31C60 15.4 48.6 3 32 3Z"
					pathLength="1"
					fill={accent}
					fillOpacity={interpolate(
						frame,
						[5, 18, durationInFrames - 15, durationInFrames - 6],
						[0, 1, 1, 0],
						{
							extrapolateLeft: 'clamp',
							extrapolateRight: 'clamp',
						},
					)}
					stroke={accent}
					strokeDasharray="1"
					strokeDashoffset={interpolate(
						frame,
						[0, 16, durationInFrames - 15, durationInFrames - 4],
						[1, 0, 0, 1],
						{
							easing: Easing.out(Easing.cubic),
							extrapolateLeft: 'clamp',
							extrapolateRight: 'clamp',
						},
					)}
					strokeLinecap="round"
					strokeLinejoin="round"
					strokeWidth="2.5"
				/>
				<circle
					cx="32"
					cy="30"
					r={interpolate(
						frame,
						[10, 21, durationInFrames - 18, durationInFrames - 8],
						[0, 9, 9, 0],
						{
							easing: Easing.out(Easing.cubic),
							extrapolateLeft: 'clamp',
							extrapolateRight: 'clamp',
						},
					)}
					fill="#eff6ff"
				/>
			</Interactive.Svg>

			<div
				style={{
					position: 'absolute',
					left: 104,
					top: 3,
					width: 790,
					height: 132,
					display: 'flex',
					flexDirection: 'column',
					justifyContent: 'center',
				}}
			>
				<div
					style={{
						height: 82,
						display: 'flex',
						alignItems: 'center',
					}}
				>
					<Interactive.Div
						cropRight={interpolate(
							frame,
							[14, 38, durationInFrames - 32, durationInFrames - 12],
							[1, 0, 0, 1],
							{
								extrapolateLeft: 'clamp',
								extrapolateRight: 'clamp',

								easing: [
									Easing.spring({
										damping: 200,
										mass: 1,
										stiffness: 100,
										allowTail: true,
										durationRestThreshold: 0.02,
										overshootClamping: false,
									}),
									Easing.linear,
									Easing.spring({
										damping: 200,
										mass: 1,
										stiffness: 100,
										allowTail: true,
										durationRestThreshold: 0.02,
										overshootClamping: false,
									}),
								],
							},
						)}
						name="Location"
						dir="auto"
						style={{
							minWidth: 0,
							color: '#ffffff',
							textShadow: '0 2px 12px rgba(0,0,0,0.85)',
							fontSize: 54,
							fontWeight: 700,
							letterSpacing: -1,
							textOverflow: 'ellipsis',
							whiteSpace: 'nowrap',
							opacity: interpolate(
								frame,
								[14, 22, durationInFrames - 22, durationInFrames - 10],
								[0, 1, 1, 0],
								{
									extrapolateLeft: 'clamp',
									extrapolateRight: 'clamp',
								},
							),
						}}
					>
						{location}
					</Interactive.Div>
				</div>
				{detail ? (
					<div
						style={{
							color: 'rgba(255,255,255,0.88)',
							textShadow: '0 2px 10px rgba(0,0,0,0.85)',
							fontSize: 34,
							fontWeight: 600,
							whiteSpace: 'nowrap',
							opacity: interpolate(
								frame,
								[22, 30, durationInFrames - 22, durationInFrames - 10],
								[0, 1, 1, 0],
								{extrapolateLeft: 'clamp', extrapolateRight: 'clamp'},
							),
						}}
					>
						{detail}
					</div>
				) : null}
			</div>
		</Interactive.Div>
	);
};

export const LocationLowerThird = Interactive.create({
	Component: LocationLowerThirdInner,
	componentName: '<LocationLowerThird>',
});