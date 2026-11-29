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

const NameLowerThirdInner: React.FC<
	InteractiveTransformProps & {
		readonly fullName?: string;
		readonly role?: string;
		readonly accent?: string;
		readonly accentText?: string;
	}
> = ({fullName = 'Alex Morgan', role = 'Creative Developer', accent = '#2563eb', accentText = '#ffffff', style}) => {
	const frame = useCurrentFrame();
	// the entry and exit animations need ~2.4 s; a shorter label is cut rather than crashing the render
	const durationInFrames = Math.max(useVideoConfig().durationInFrames, 72);

	return (
		<Interactive.Div
			name="Container"
			showInTimeline={false}
			style={{
				display: 'flex',
				flexDirection: 'column',
				alignItems: 'flex-start',
				maxWidth: 900,
				boxSizing: 'border-box',
				fontFamily: BODY,
				...style,
			}}
		>
			<Interactive.Div
				cropRight={interpolate(
					frame,
					[0, 20, durationInFrames - 24, durationInFrames - 4],
					[1, 0, 0, 1],
					{
						easing: [
							Easing.bezier(0.65, 0, 0.35, 1),
							Easing.linear,
							Easing.bezier(0.65, 0, 0.35, 1),
						],
						extrapolateLeft: 'clamp',
						extrapolateRight: 'clamp',
					},
				)}
				name="Name bar"
				style={{
					display: 'flex',
					alignItems: 'center',
					height: 66,
					boxSizing: 'border-box',
					padding: '0 24px',
					overflow: 'hidden',
					backgroundColor: accent,
					color: accentText,
					fontSize: 34,
					fontWeight: 700,
					letterSpacing: 1,
					lineHeight: 1,
					whiteSpace: 'nowrap',
				}}
			>
				{fullName}
			</Interactive.Div>
			{role ? <Interactive.Div
				cropRight={interpolate(
					frame,
					[4, 24, durationInFrames - 28, durationInFrames - 8],
					[1, 0, 0, 1],
					{
						easing: [
							Easing.bezier(0.65, 0, 0.35, 1),
							Easing.linear,
							Easing.bezier(0.65, 0, 0.35, 1),
						],
						extrapolateLeft: 'clamp',
						extrapolateRight: 'clamp',
					},
				)}
				name="Title bar"
				style={{
					display: 'flex',
					alignItems: 'center',
					height: 66,
					boxSizing: 'border-box',
					padding: '0 24px',
					overflow: 'hidden',
					backgroundColor: 'rgba(16,18,24,0.88)',
					color: '#ffffff',
					fontSize: 34,
					fontWeight: 700,
					letterSpacing: 1,
					lineHeight: 1,
					whiteSpace: 'nowrap',
				}}
			>
				{role}
			</Interactive.Div> : null}
		</Interactive.Div>
	);
};

export const NameLowerThird = Interactive.create({
	Component: NameLowerThirdInner,
	componentName: '<NameLowerThird>',
});